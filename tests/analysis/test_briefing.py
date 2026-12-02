"""T-L1..T-L3, T-B1..T-B10, T-D1..T-D7."""
import copy
import json
import logging
from types import SimpleNamespace

import jsonschema
import pytest

from thesis_drift.analysis import changes, llm
from thesis_drift.analysis.briefing import build_briefing

from .helpers import ROOT, THESES, UNIVERSE, item, news, position, snapshot, standard_prices

SCHEMA = json.loads((ROOT / "docs/contracts/briefing.schema.json").read_text())


class FakeClient:
    """Returns queued outputs; an Exception instance is raised. Callable outputs get the user payload."""

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.calls.append(kw)
        out = self.outputs.pop(0) if len(self.outputs) > 1 else self.outputs[0]
        if isinstance(out, Exception):
            raise out
        if callable(out):
            out = out(kw)
        content = out if isinstance(out, str) else json.dumps(out)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


def good(ticker, status="confirming", **kw):
    d = {"ticker": ticker, "status": status, "headline": f"{ticker} headline",
         "what_changed": [{"text": "x", "refs": ["obs:ret_1d"]}], "evidence": [],
         "price_read": {"classification": "consistent", "scope": "none", "text": "t", "refs": ["obs:ret_1d"]},
         "threshold_readings": [], "catalyst_reviews": [],
         "gap": {"present": False, "observation": None, "would_have_to_be_true": [], "thesis_coverage": "not_applicable",
                 "element_ids": []}, "takeaway": "t", "next_question": "q"}
    d.update(kw)
    return d


def book(unp_start=200.0, hyatt_start=30.0, unp_last=0.0, hyatt_news_status="ok"):
    prices = standard_prices("UNP", "XLI", stock_last=unp_last, start=unp_start)
    prices.update({k: v for k, v in standard_prices("H", "XLY", start=hyatt_start).items() if k != "SPY"})
    snap = snapshot(prices, {"UNP": news("UNP", [item("UNP", 1, "Union Pacific sets results date")]),
                             "H": news("H", status=hyatt_news_status)})
    pos = [position("UNP", "long", 6.5, entry_price=200.0, company="Union Pacific"),
           position("H", "short", 4.0, entry_date="2026-08-21", entry_price=32.0, company="Hyatt Hotels")]
    return pos, snap


def run(pos, snap, client=None, baseline=None, llm_on=True, date="2026-11-12"):
    return build_briefing(pos, THESES, UNIVERSE, snap, baseline, date, "a" * 64, llm=llm_on, client=client)


def P(b, t):
    return next(p for p in b["positions"] if p["ticker"] == t)


def test_l1_retry_with_error_then_success():
    pos, snap = book()
    bad = good("UNP", evidence=[{"news_id": "UNP-nope000000", "element_ids": [], "direction": "supports",
                                  "why": "w", "quote": "q"}])
    client = FakeClient([bad, good("UNP")])
    b = run(pos[:1], snap, client)
    assert P(b, "UNP")["llm_status"] == "ok"
    assert len(client.calls) == 2
    assert "unknown news_id" in client.calls[1]["messages"][-1]["content"]


def test_l2_always_failing_client_without_breach():
    pos, snap = book()
    b = run(pos, snap, FakeClient([RuntimeError("down")]))
    p = P(b, "H")
    assert p["llm_status"] == "failed" and p["status"] == "inconclusive" and p["status_basis"] == "llm_unavailable"
    assert p["interpretation"] is None and p["headline"]
    assert any("Model unavailable" in w for w in b["warnings"])


def test_l3_key_never_logged(monkeypatch, caplog):
    sentinel = "sk-SENTINEL-DO-NOT-LOG-123"
    monkeypatch.setenv("OPENAI_API_KEY", sentinel)
    pos, snap = book()
    caplog.set_level(logging.DEBUG)
    b = run(pos, snap, FakeClient([RuntimeError(f"auth failed for {sentinel}")]))
    assert sentinel not in caplog.text
    assert sentinel not in json.dumps(b)


def test_b1_no_llm_validates_all_positions():
    pos, snap = book()
    b = run(pos, snap, llm_on=False)
    jsonschema.validate(b, SCHEMA)
    assert {p["ticker"] for p in b["positions"]} == {"UNP", "H"}
    assert all(p["llm_status"] == "skipped" for p in b["positions"])


def test_b2_price_breach_overrides_model():
    pos, snap = book(unp_start=170.0)
    b = run(pos[:1], snap, FakeClient([good("UNP", "confirming")]))
    p = P(b, "UNP")
    assert p["status"] == "break" and p["status_basis"] == "deterministic_breach"


def test_b3_breach_survives_model_failure():
    pos, snap = book(unp_start=170.0)
    b = run(pos[:1], snap, FakeClient([RuntimeError("down")]))
    p = P(b, "UNP")
    assert (p["status"], p["status_basis"], p["llm_status"]) == ("break", "deterministic_breach", "failed")
    assert p["interpretation"] is None
    risk = next(a for a in p["assumptions"] if a["element_id"] == "UNP-RISK")
    assert risk["check"] == "breached" and risk["observed"] and risk["basis"] == "price"
    assert p["headline"] == p["observations"][0]["text"] and "UNP-RISK" in p["headline"]


def test_b4_ranking_tier_salience_ticker():
    pos, snap = book(unp_start=170.0)
    b = run(pos, snap, llm_on=False)
    assert [p["ticker"] for p in b["positions"]] == ["UNP", "H"]  # break first
    assert [p["rank"] for p in b["positions"]] == [1, 2]
    pos2, snap2 = book()
    b2 = run(pos2, snap2, llm_on=False)
    # both inconclusive: UNP 6.5 x 2 (imminent catalyst) > H 4.0 x 2
    assert [p["ticker"] for p in b2["positions"]] == ["UNP", "H"]


def test_b5_attention_reason():
    pos, snap = book(unp_start=170.0)
    b = run(pos[:1], snap, llm_on=False)
    assert P(b, "UNP")["attention_reason"].startswith("Material Break; 6.5% of NAV")
    assert "review due" in P(b, "UNP")["attention_reason"]


def test_b6_counts_and_coverage():
    pos, snap = book()
    snap["prices"]["H"] = dict(snap["prices"]["H"], status="failed", bars=[])
    b = run(pos, snap, llm_on=False)
    pf = b["portfolio"]
    assert sum(pf["counts"].values()) == pf["position_count"] == 2
    assert pf["contrib_coverage_pct"] == pytest.approx(100 * 6.5 / 10.5, abs=0.1)


def test_b7_failed_news_said_unavailable_in_prompt():
    pos, snap = book(hyatt_news_status="failed")
    client = FakeClient([good("H")])
    b = run(pos[1:], snap, client)
    assert P(b, "H")["news_status"] == "failed"
    assert "news unavailable" in client.calls[0]["messages"][1]["content"]


def test_b8_csv_hash_recorded():
    pos, snap = book()
    assert run(pos, snap, llm_on=False)["thesis_csv_sha256"] == "a" * 64


def test_b9_warnings():
    pos, snap = book()
    snap["prices"]["XLY"] = dict(snap["prices"]["XLY"], status="failed", bars=[])
    b = run(pos, snap, llm_on=False)
    assert any("No previous briefing" in w for w in b["warnings"])
    assert any("XLY" in w for w in b["warnings"])
    base = run(pos, snap, llm_on=False)
    snap2 = book()[1]
    b2 = run(pos, snap2, llm_on=False, baseline=base, date="2026-11-13")
    assert b2["warnings"] == []


def test_b10_contribution():
    pos, snap = book(unp_last=-0.02)
    b = run(pos, snap, llm_on=False)
    nv = P(b, "UNP")["market"]["contrib_1d_bps"]
    assert nv == pytest.approx(6.5 * -0.02 * 100, abs=0.01)


# --- change detection -------------------------------------------------------

def _p(status, basis="model", streak=0, checks=None, news_ids=(), cats=()):
    return {"ticker": "X", "status": status, "status_basis": basis,
            "assumptions": [{"element_id": k, "check": v} for k, v in (checks or {}).items()],
            "evidence": [{"news_id": n} for n in news_ids], "catalysts": list(cats),
            "change": {"drift_streak": streak}, "_briefing_date": "2026-11-12"}


def _base(prev):
    return {"briefing_date": "2026-11-11", "positions": [prev]}


def test_d1_no_baseline():
    c = changes.diff(_p("challenging"), None)
    assert c["drift_change"] == "no_baseline" and c["previous_status"] is None and c["drift_streak"] == 1


def test_d2_baseline_selection(tmp_path):
    pos, snap = book()
    good_doc = run(pos, snap, llm_on=False, date="2026-11-10")
    (tmp_path / "2026-11-10.json").write_text(json.dumps(good_doc))
    (tmp_path / "2026-11-11.json").write_text("{not json")
    (tmp_path / "2026-11-12.json").write_text(json.dumps(good_doc))
    warns = []
    b = changes.load_baseline(tmp_path, "2026-11-12", warns)
    assert b["briefing_date"] == "2026-11-10" and warns


@pytest.mark.parametrize("prev,cur,expect", [
    ("confirming", "challenging", "new"), ("challenging", "challenging", "continuing"),
    ("unexplained", "break", "escalating"), ("break", "challenging", "improving"),
    ("challenging", "confirming", "resolved"), ("inconclusive", "confirming", "none")])
def test_d3_transitions(prev, cur, expect):
    assert changes.diff(_p(cur), _base(_p(prev)))["drift_change"] == expect


def test_d4_not_comparable():
    assert changes.diff(_p("challenging"), _base(_p("inconclusive", "llm_unavailable")))["drift_change"] == "not_comparable"
    assert changes.diff(_p("break", "deterministic_breach"), _base(_p("inconclusive", "llm_unavailable")))["drift_change"] == "new"


def test_d5_streak():
    assert changes.diff(_p("challenging"), _base(_p("challenging", streak=2)))["drift_streak"] == 3
    assert changes.diff(_p("challenging"), _base(_p("confirming")))["drift_streak"] == 1
    assert changes.diff(_p("challenging"), _base(_p("inconclusive", "llm_unavailable")))["drift_streak"] == 1
    assert changes.diff(_p("confirming"), _base(_p("challenging", streak=4)))["drift_streak"] == 0


def test_d6_element_and_news_changes():
    cur = _p("challenging", checks={"X-RISK": "breached", "X-INV1": "unverified"}, news_ids=("n1", "n2"),
             cats=[{"element_id": "X-CAT1", "event_date": "2026-11-11"}, {"element_id": "X-CAT2", "event_date": "2026-11-20"}])
    prev = _p("challenging", checks={"X-RISK": "at_risk", "X-INV1": "unverified"}, news_ids=("n1",))
    c = changes.diff(cur, _base(prev))
    assert c["assumption_changes"] == [{"element_id": "X-RISK", "from": "at_risk", "to": "breached"}]
    assert c["new_news_ids"] == ["n2"] and c["catalysts_passed_since_baseline"] == ["X-CAT1"]


def test_d7_ticker_absent_from_baseline():
    other = dict(_p("challenging"), ticker="Y")
    assert changes.diff(_p("challenging"), _base(other))["drift_change"] == "no_baseline"


def test_headline_ids_stripped():
    from thesis_drift.analysis.briefing import clean_headline
    h = "Freight outlook under review (UNP-001abc1234; obs:ret_5d)"
    assert clean_headline(h) == "Freight outlook under review"
    assert clean_headline("Terminal update; crew hours reviewed") == "Terminal update; crew hours reviewed"


class QuotaError(Exception):
    code = "insufficient_quota"
    status_code = 429


def test_quota_exhaustion_stops_all_further_calls(monkeypatch):
    llm.QUOTA_EXHAUSTED.clear()
    monkeypatch.setattr(llm, "BACKOFF_S", (0, 0))
    pos, snap = book()
    client = FakeClient([QuotaError("Error code: 429 - You have no credits remaining.")])
    b = run(pos, snap, client)
    try:
        assert len(client.calls) <= 2  # at most the calls already in flight; no retries
        assert all(p["llm_status"] == "failed" for p in b["positions"])
        assert any("credits exhausted" in w for w in b["warnings"])
        assert any("credits exhausted" in d for p in b["positions"] for d in p["data_quality"])
    finally:
        llm.QUOTA_EXHAUSTED.clear()


def test_transient_rate_limit_is_retried(monkeypatch):
    llm.QUOTA_EXHAUSTED.clear()
    monkeypatch.setattr(llm, "BACKOFF_S", (0, 0))

    class RateLimitError(Exception):
        status_code = 429
        code = "rate_limit_exceeded"

    pos, snap = book()
    client = FakeClient([RateLimitError("slow down"), good("UNP")])
    b = run(pos[:1], snap, client)
    assert P(b, "UNP")["llm_status"] == "ok" and len(client.calls) == 2


def test_confirm_classify():
    from thesis_drift.analysis.confirm import classify
    mk = lambda *s: {"positions": [{"ticker": f"T{i}", "llm_status": x} for i, x in enumerate(s)]}
    assert classify(mk("ok", "ok"))[0] == "complete"
    assert classify(mk("ok", "failed")) == ("partial", ["T1"])
    assert classify(mk("failed", "failed"))[0] == "failed"
