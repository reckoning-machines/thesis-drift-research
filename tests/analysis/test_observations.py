"""T-O1..T-O11: deterministic observations."""
from datetime import date

import pytest

from thesis_drift.analysis.observations import catalysts, compute, price_checks
from thesis_drift.theses.elements import Thesis

from .helpers import (THESES, UNIVERSE, alt, bars_from_returns, news, position, series, snapshot,
                      standard_prices)


def obs_for(ticker, prices, side="long", pct=5.0, news_feed=None, **pos_kw):
    snap = snapshot(prices, {ticker: news_feed or news(ticker)})
    return compute(position(ticker, side, pct, **pos_kw), THESES[ticker], snap, UNIVERSE, "2026-11-12")


def test_o1_returns_hand_computed():
    rets = [0.0] * 70 + [0.01, -0.02, 0.03, 0.01, 0.02, -0.01]
    prices = {"UNP": series("UNP", bars_from_returns(rets)), "XLI": series("XLI", bars_from_returns([0.0] * 76)),
              "SPY": series("SPY", bars_from_returns([0.0] * 76))}
    m = obs_for("UNP", prices).market
    assert m["ret_1d"] == pytest.approx(-0.01, abs=1e-6)
    assert m["ret_5d"] == pytest.approx(0.98 * 1.03 * 1.01 * 1.02 * 0.99 - 1, abs=1e-6)


def test_o2_short_signs_and_contribution():
    prices = standard_prices("H", "XLY", stock_last=-0.05)
    m = obs_for("H", prices, side="short", pct=4.0).market
    assert m["pos_ret_1d"] == pytest.approx(-m["ret_1d"])
    assert m["contrib_1d_bps"] == pytest.approx(20.0, abs=0.01)


def test_o3_z_scores_and_short_history():
    prices = standard_prices("UNP", "XLI", stock_last=-0.03, vol=0.015)
    m = obs_for("UNP", prices).market
    assert m["z_1d"] == pytest.approx(-0.03 / 0.015, rel=0.05)
    short = {k: dict(v, bars=v["bars"][-40:]) for k, v in prices.items()}
    o = obs_for("UNP", short)
    assert o.market["z_1d"] is None and o.market["z_rel_sector_1d"] is None
    assert not o.market["idiosyncratic_move"] and not o.market["market_move"]
    assert any("z-scores unavailable" in d for d in o.data_quality)


def test_o4_idiosyncratic_move():
    m = obs_for("UNP", standard_prices("UNP", "XLI", stock_last=-0.06, etf_last=0.0, vol=0.015)).market
    assert m["idiosyncratic_move"] and not m["market_move"]


def test_o5_market_move_not_idiosyncratic():
    m = obs_for("UNP", standard_prices("UNP", "XLI", stock_last=-0.04, etf_last=-0.04, spy_last=-0.03,
                                        vol=0.015)).market
    assert m["market_move"] and not m["idiosyncratic_move"]


def _thesis_with_level(kind, value):
    from tests.theses.test_theses import _row
    r = _row(ticker="T", element_id="T-RISK", kind="risk_control", check_kind=kind, operator="<" if "below" in kind else ">",
             value=str(value), unit="USD", source_text="level")
    return Thesis("T", [r])


@pytest.mark.parametrize("close,state", [(49.9, "breached"), (51.0, "at_risk"), (200.0, "ok")])
def test_o6_long_price_check(close, state):
    t = _thesis_with_level("price_close_below", 50)
    c = price_checks(t, {"last_close": close, "last_date": "2026-11-11", "stale": False}, "long")
    assert c["T-RISK"]["check"] == state


def test_o6_short_price_check():
    t = _thesis_with_level("price_close_above", 40)
    c = price_checks(t, {"last_close": 40.5, "last_date": "2026-11-11", "stale": False}, "short")
    assert c["T-RISK"]["check"] == "breached" and c["T-RISK"]["basis"] == "price"


def test_o7_catalyst_states():
    cats = {c["element_id"]: c for c in catalysts(THESES["UNP"], date(2026, 11, 12))}
    assert cats["UNP-CAT1"]["state"] == "passed" and cats["UNP-CAT1"]["review_due"]  # Oct 28: 15 days ago
    assert cats["UNP-CAT3"]["state"] == "upcoming" and cats["UNP-CAT3"]["imminent"] and cats["UNP-CAT3"]["days_away"] == 6
    assert cats["UNP-CAT4"]["state"] == "upcoming" and not cats["UNP-CAT4"]["imminent"]
    later = {c["element_id"]: c for c in catalysts(THESES["UNP"], date(2026, 11, 20))}
    assert not later["UNP-CAT1"]["review_due"]  # 23 days ago
    assert later["UNP-CAT3"]["review_due"]
    today = {c["element_id"]: c for c in catalysts(THESES["UNP"], date(2026, 11, 18))}
    assert today["UNP-CAT3"]["state"] == "today" and today["UNP-CAT3"]["imminent"]
    wcn = {c["element_id"]: c for c in catalysts(THESES["WCN"], date(2026, 11, 12))}
    assert wcn["WCN-CAT4"]["state"] == "undated"  # "Q1 2027"
    assert wcn["WCN-CAT3"]["event_date"] == "2026-12-01"  # range uses first day


def test_o8_stale():
    prices = standard_prices("UNP", "XLI")
    prices["UNP"]["bars"] = prices["UNP"]["bars"][:-1]
    o = obs_for("UNP", prices)
    assert o.market["stale"] and any("stale" in d for d in o.data_quality)


def test_o9_missing_series():
    prices = standard_prices("UNP", "XLI")
    prices["UNP"] = series("UNP", [], status="failed")
    o = obs_for("UNP", prices)
    assert o.market is None
    assert o.checks["UNP-RISK"]["check"] == "not_evaluated"


def test_o9a_non_usd_is_missing():
    prices = standard_prices("UNP", "XLI")
    prices["UNP"]["currency"] = "EUR"
    o = obs_for("UNP", prices)
    assert o.market is None and o.checks["UNP-RISK"]["check"] == "not_evaluated"
    assert any("not USD" in d for d in o.data_quality)


def test_o10_split_after_entry_nulls_returns():
    prices = standard_prices("UNP", "XLI")
    prices["UNP"]["splits"] = [{"date": "2026-10-01", "ratio": "2:1"}]
    o = obs_for("UNP", prices, entry_date="2026-08-20")
    assert o.market["ret_since_entry"] is None and o.market["pos_ret_since_entry"] is None
    assert o.market["ret_since_written"] is None
    prices["UNP"]["splits"] = [{"date": "2026-06-01", "ratio": "2:1"}]
    o = obs_for("UNP", prices, entry_date="2026-08-20")
    assert o.market["ret_since_entry"] is not None


def test_o11_observation_order_and_refs():
    prices = standard_prices("UNP", "XLI", stock_last=-0.06, start=170.0)
    o = obs_for("UNP", prices, news_feed=news("UNP", status="failed"))
    kinds = [i["kind"] for i in o.items]
    order = ["threshold", "price", "catalyst", "news", "data"]
    assert kinds == sorted(kinds, key=order.index)
    assert kinds[0] == "threshold" and all(i["refs"] for i in o.items if i["kind"] in ("threshold", "price"))
    assert any("news unavailable" in i["text"] for i in o.items)
