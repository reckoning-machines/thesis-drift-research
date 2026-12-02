"""T-V1..T-V18 (incl. T-V11a, T-V13a, T-V13b): rejection, threshold evidence and status gates."""
import copy

import pytest

from thesis_drift.analysis import validator as V
from thesis_drift.analysis.observations import compute

from .helpers import THESES, UNIVERSE, item, news, position, snapshot, standard_prices

NV_ITEMS = [
    item("UNP", 1, "Union Pacific guides fourth-quarter freight revenue to $5 billion"),
    item("UNP", 2, "Union Pacific guides fourth-quarter operating margin to 33%"),
    item("UNP", 3, "Union Pacific guides freight revenue to $5 billion"),
    item("UNP", 4, "Union Pacific guides fourth-quarter freight revenue to $5 million"),
    item("UNP", 5, "Union Pacific reports third-quarter freight revenue of $5 billion, guides fourth-quarter freight revenue to $8 billion"),
    item("UNP", 6, "Union Pacific guides fiscal 2028 operating margin to 32% to 33%"),
    item("UNP", 7, "Union Pacific guides fiscal 2028 operating margin to 33% to 35%"),
    item("UNP", 8, "Union Pacific guides fiscal 2028 operating margin to 35% to 36%"),
    item("UNP", 9, "Other railroad defers yard expansion"),
    item("UNP", 10, "Union Pacific evaluates yard expansion"),
    item("UNP", 11, "Union Pacific defers yard expansion"),
    item("UNP", 12, "Another railroad guides fourth-quarter freight revenue to $5 billion"),
]


def make_ctx(stock_last=0.0, etf_last=0.0, items=NV_ITEMS, thesis=None):
    prices = standard_prices("UNP", "XLI", stock_last=stock_last, etf_last=etf_last, start=200.0)
    snap = snapshot(prices, {"UNP": news("UNP", items)})
    th = thesis or THESES["UNP"]
    o = compute(position("UNP", entry_price=200.0), th, snap, UNIVERSE, "2026-11-12")
    return V.Context(ticker="UNP", thesis=th, uni_row=UNIVERSE["UNP"], news={i["id"]: i for i in items}, obs=o,
                     review_due={c["element_id"] for c in o.catalysts if c["review_due"]})


def raw(**kw):
    base = {"ticker": "UNP", "status": "inconclusive", "headline": "h",
            "what_changed": [{"text": "x", "refs": ["obs:ret_1d"]}], "evidence": [],
            "price_read": {"classification": "inconclusive", "scope": "none", "text": "t", "refs": ["obs:ret_1d"]},
            "threshold_readings": [], "catalyst_reviews": [],
            "gap": {"present": False, "observation": None, "would_have_to_be_true": [], "thesis_coverage": "not_applicable",
                    "element_ids": []},
            "takeaway": "t", "next_question": "q"}
    base.update(kw)
    return base


def nid(n):
    return f"UNP-{n:0>10}"


def reading(n, eid, low, high=None, unit="USD_bn", quote=None):
    title = NV_ITEMS[n - 1]["title"]
    return {"element_id": eid, "news_id": nid(n), "quote": quote or title, "reported_low": low,
            "reported_high": low if high is None else high, "unit": unit}


def test_v1_unknown_news_id():
    r = raw(evidence=[{"news_id": "UNP-zzzzzzzzzz", "element_ids": [], "direction": "supports", "why": "w", "quote": "q"}])
    assert any("unknown news_id" in e for e in V.reject_errors(r, make_ctx()))


def test_v2_other_ticker_news_id():
    r = raw(evidence=[{"news_id": "WCN-0000000001", "element_ids": [], "direction": "supports", "why": "w", "quote": "q"}])
    assert V.reject_errors(r, make_ctx())


def test_v3_quote_must_be_verbatim_modulo_whitespace_case_quotes():
    ctx = make_ctx(items=[item("UNP", 1, "Union Pacific’s  board weighs CEO")])
    ok = raw(evidence=[{"news_id": nid(1), "element_ids": [], "direction": "neutral", "why": "w",
                        "quote": "union pacific's board weighs ceo"}])
    bad = raw(evidence=[{"news_id": nid(1), "element_ids": [], "direction": "neutral", "why": "w",
                         "quote": "Union Pacific board fires CEO"}])
    assert V.reject_errors(ok, ctx) == []
    assert any("verbatim" in e for e in V.reject_errors(bad, ctx))


def test_v4_unknown_element_and_ticker_mismatch():
    r = raw(ticker="WCN", gap={"present": True, "observation": "o", "would_have_to_be_true": [], "thesis_coverage": "partial",
                                "element_ids": ["UNP-INV99"]})
    errs = V.reject_errors(r, make_ctx())
    assert any("ticker must be" in e for e in errs) and any("UNP-INV99" in e for e in errs)


def test_v5_refs_and_headline_length():
    r = raw(what_changed=[{"text": "x", "refs": []}, {"text": "y", "refs": ["obs:nonsense"]}], headline="h" * 141)
    errs = V.reject_errors(r, make_ctx())
    assert any("no refs" in e for e in errs) and any("does not resolve" in e for e in errs)
    assert any("headline" in e for e in errs)


def apply(r, ctx=None):
    return V.apply(copy.deepcopy(r), ctx or make_ctx())


def test_v6_verified_metric_breach():
    _, checks, notes, status, _ = apply(raw(threshold_readings=[reading(1, "UNP-INV1", 5)]))
    assert checks["UNP-INV1"]["check"] == "breached" and checks["UNP-INV1"]["basis"] == "news_reported"


def test_v7_company_mismatch():
    _, checks, notes, *_ = apply(raw(threshold_readings=[reading(12, "UNP-INV1", 5)]))
    assert checks["UNP-INV1"]["check"] == "unverified" and any("company" in n for n in notes)


def test_v8_metric_mismatch():
    _, checks, notes, *_ = apply(raw(threshold_readings=[reading(2, "UNP-INV1", 33, unit="USD_bn")]))
    assert checks["UNP-INV1"]["check"] == "unverified"


def test_v9_period_missing():
    _, checks, notes, *_ = apply(raw(threshold_readings=[reading(3, "UNP-INV1", 5)]))
    assert checks["UNP-INV1"]["check"] == "unverified" and any("Q4" in n for n in notes)


def test_v10_scale_and_unit_mismatch():
    _, checks, notes, *_ = apply(raw(threshold_readings=[reading(4, "UNP-INV1", 5)]))
    assert checks["UNP-INV1"]["check"] == "unverified" and any("scale" in n for n in notes)
    _, checks, notes, *_ = apply(raw(threshold_readings=[reading(1, "UNP-INV1", 5, unit="USD_mn")]))
    assert checks["UNP-INV1"]["check"] == "unverified" and any("unit" in n for n in notes)


def test_v11_number_not_in_quote():
    _, checks, notes, *_ = apply(raw(threshold_readings=[reading(1, "UNP-INV1", 2)]))
    assert checks["UNP-INV1"]["check"] == "unverified" and any("number" in n for n in notes)


def test_v11a_same_clause_rule():
    _, checks, *_ = apply(raw(threshold_readings=[reading(5, "UNP-INV1", 8)]))
    assert checks["UNP-INV1"]["check"] == "ok"
    _, checks, *_ = apply(raw(threshold_readings=[reading(5, "UNP-INV1", 5)]))
    assert checks["UNP-INV1"]["check"] == "unverified"


@pytest.mark.parametrize("n,low,high,state", [(6, 32, 33, "breached"), (7, 33, 35, "unverified"), (8, 35, 36, "ok")])
def test_v12_ranges(n, low, high, state):
    _, checks, *_ = apply(raw(threshold_readings=[reading(n, "UNP-INV2", low, high, unit="pct")]))
    assert checks["UNP-INV2"]["check"] == state


def event(n):
    return {"element_id": "UNP-INV5", "news_id": nid(n), "quote": NV_ITEMS[n - 1]["title"], "reported_low": None,
            "reported_high": None, "unit": None}


def test_v13a_event_negative_cases():
    for n in (9, 10):  # unrelated company; company named without occurrence
        _, checks, notes, status, _ = apply(raw(status="confirming", threshold_readings=[event(n)]))
        assert checks["UNP-INV5"]["check"] == "not_evaluated" and status == "confirming" and notes
    th = copy.deepcopy(THESES["UNP"])
    th.by_id("UNP-INV5")["evidence_terms"] = ""
    ctx = make_ctx(thesis=th)
    _, checks, notes, status, _ = apply(raw(status="confirming", threshold_readings=[event(11)]), ctx)
    assert checks["UNP-INV5"]["check"] == "not_evaluated" and status == "confirming"


def test_v13b_event_positive_case_and_floor():
    _, checks, notes, status, adjusted = apply(raw(status="confirming", threshold_readings=[event(11)]))
    assert checks["UNP-INV5"]["check"] == "reported" and checks["UNP-INV5"]["basis"] == "news_reported"
    assert status == "challenging" and adjusted


def test_v14_unexplained_requires_idiosyncratic():
    _, _, notes, status, _ = apply(raw(status="unexplained"))
    assert status == "inconclusive" and notes
    _, _, _, status, _ = apply(raw(status="unexplained"), make_ctx(stock_last=-0.07))
    assert status == "unexplained"


def test_v15_challenging_needs_evidence():
    _, _, notes, status, adjusted = apply(raw(status="challenging"))
    assert status == "inconclusive" and adjusted
    r = raw(status="challenging", evidence=[{"news_id": nid(10), "element_ids": [], "direction": "challenges",
                                             "why": "w", "quote": NV_ITEMS[9]["title"]}])
    assert apply(r)[3] == "challenging"


def test_v16_catalyst_outcome_needs_news():
    r = raw(catalyst_reviews=[{"element_id": "UNP-CAT1", "outcome": "missed", "text": "t", "news_ids": []}])
    out, _, notes, *_ = apply(r)
    assert out["catalyst_reviews"][0]["outcome"] == "no_evidence"


def test_v17_market_move_is_not_failure():
    ctx = make_ctx(stock_last=-0.04, etf_last=-0.04)
    assert ctx.obs.market_move and not ctx.obs.idiosyncratic
    r = raw(status="challenging", price_read={"classification": "inconsistent", "scope": "market", "text": "t",
                                              "refs": ["obs:ret_1d"]})
    assert apply(r, ctx)[3] == "inconclusive"


def test_v18_guard_notes_and_adjusted_flag():
    _, _, notes, status, adjusted = apply(raw(status="unexplained"))
    assert adjusted and len(notes) == 1
