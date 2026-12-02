"""Deterministic observations (ANALYTICAL_SPEC §2): price metrics, flags, price threshold checks, catalyst
state and verified observation items. No model involvement; every value here is reproducible from inputs."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from statistics import stdev

from ..theses.elements import Thesis, effective_text, is_edited

Z_WINDOW = 60
MIN_BARS = 61
AT_RISK = 0.05
REVIEW_DUE_DAYS = 21
IMMINENT_DAYS = 7


@dataclass
class Observations:
    ticker: str
    market: dict | None
    checks: dict[str, dict]            # element_id -> assumption check fields
    catalysts: list[dict]
    items: list[dict]                  # verified observation items (§2.5)
    data_quality: list[str]
    values: dict[str, object] = field(default_factory=dict)  # obs:<key> resolvable values
    price_status: str = "failed"
    news_status: str = "failed"

    @property
    def idiosyncratic(self) -> bool:
        return bool(self.market and self.market["idiosyncratic_move"])

    @property
    def market_move(self) -> bool:
        return bool(self.market and self.market["market_move"])


def _d(s) -> date:
    return s if isinstance(s, date) else date.fromisoformat(s)


def _usable(series: dict | None) -> bool:
    return bool(series and series.get("status") != "failed" and series.get("bars")
                and (series.get("currency") in (None, "USD")))


def _returns(closes: list[float]) -> list[float]:
    return [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]


def _ret(closes: list[float], n: int) -> float | None:
    return closes[-1] / closes[-1 - n] - 1 if len(closes) > n else None


def _sd(xs: list[float]) -> float | None:
    xs = xs[-Z_WINDOW:]
    if len(xs) < 2:
        return None
    s = stdev(xs)
    return s if s > 0 else None


def _align(a: list[dict], b: list[dict]) -> tuple[list[float], list[float]]:
    bm = {x["date"]: x["close"] for x in b}
    pairs = [(x["close"], bm[x["date"]]) for x in a if x["date"] in bm]
    return [p[0] for p in pairs], [p[1] for p in pairs]


def _round(x, n=6):
    return None if x is None else round(x, n)


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:+.1f}%"


def _money(x: float) -> str:
    return f"${x:,.2f}"


def price_metrics(position: dict, thesis: Thesis, snapshot: dict, sector_etf: str | None,
                  dq: list[str]) -> dict | None:
    t = position["ticker"]
    prices = snapshot["prices"]
    s = prices.get(t)
    if not _usable(s):
        if s and s.get("currency") not in (None, "USD"):
            dq.append(f"Price series for {t} is in {s.get('currency')}, not USD; treated as missing")
        else:
            dq.append(f"Price data unavailable for {t}")
        return None
    bars = [{**b, "close": round(b["close"], 4)} for b in s["bars"]]
    closes = [b["close"] for b in bars]
    last = bars[-1]
    sign = 1 if position["side"] == "long" else -1
    expected = _d(snapshot["expected_session_date"])
    stale = _d(last["date"]) < expected
    if stale:
        dq.append(f"Prices for {t} are stale: last close {last['date']}, expected {expected.isoformat()}")

    rets = _returns(closes)
    m = {"last_close": round(last["close"], 2), "last_date": last["date"], "stale": stale}
    m["ret_1d"], m["ret_5d"], m["ret_20d"] = _ret(closes, 1), _ret(closes, 5), _ret(closes, 20)

    splits = [sp["date"] for sp in s.get("splits", [])]
    entry_date = position["entry_date"]
    m["ret_since_entry"] = last["close"] / position["entry_price"] - 1
    if any(d > entry_date for d in splits):
        m["ret_since_entry"] = None
        dq.append(f"Return since entry for {t} is n/a: split after entry date")
    paw = thesis.meta_value("price_at_writing")
    written = (thesis.meta("date_written") or {}).get("event_date") or ""
    m["ret_since_written"] = last["close"] / paw - 1 if paw else None
    if paw and written and any(d > written for d in splits):
        m["ret_since_written"] = None
        dq.append(f"Return since written for {t} is n/a: split after the thesis date")
    m["pos_ret_1d"] = None if m["ret_1d"] is None else sign * m["ret_1d"]
    m["pos_ret_since_entry"] = None if m["ret_since_entry"] is None else sign * m["ret_since_entry"]
    m["pos_ret_since_written"] = None if m["ret_since_written"] is None else sign * m["ret_since_written"]

    enough = len(bars) >= MIN_BARS
    if not enough:
        dq.append(f"Only {len(bars)} bars for {t}; z-scores unavailable")
    sd1 = _sd(rets[:-1]) if enough else None
    m["z_1d"] = m["ret_1d"] / sd1 if (sd1 and m["ret_1d"] is not None) else None

    for key, sym in (("spy", "SPY"), ("sector", sector_etf)):
        bs = prices.get(sym) if sym else None
        m[f"rel_{key}_1d"] = m[f"rel_{key}_5d"] = None
        if key == "sector":
            m["z_rel_sector_1d"] = m["z_rel_sector_5d"] = None
        if not _usable(bs):
            dq.append(f"Benchmark {sym or 'sector ETF'} unavailable; relative metrics vs {key} are null")
            continue
        a, b = _align(bars, bs["bars"])
        if len(a) < 6:
            continue
        m[f"rel_{key}_1d"] = _ret(a, 1) - _ret(b, 1)
        m[f"rel_{key}_5d"] = _ret(a, 5) - _ret(b, 5)
        if key == "sector" and len(a) >= MIN_BARS and enough:
            rel_daily = [x - y for x, y in zip(_returns(a), _returns(b))]
            sd = _sd(rel_daily[:-1])
            if sd:
                m["z_rel_sector_1d"] = m["rel_sector_1d"] / sd
                m["z_rel_sector_5d"] = m["rel_sector_5d"] / (sd * math.sqrt(5))
    z1, zs1, zs5 = m["z_1d"], m.get("z_rel_sector_1d"), m.get("z_rel_sector_5d")
    m["idiosyncratic_move"] = bool((zs1 is not None and abs(zs1) >= 2) or (zs5 is not None and abs(zs5) >= 2))
    m["market_move"] = bool(z1 is not None and abs(z1) >= 2 and zs1 is not None and abs(zs1) < 1.5)
    m["contrib_1d_bps"] = None if m["ret_1d"] is None else sign * position["pct_of_nav"] * m["ret_1d"] * 100
    m["price_at_writing"] = paw
    m["target_base"] = thesis.meta_value("target_base")
    scen = {r["label"]: r for r in thesis.of("scenario")}
    m["target_bull"] = float(scen["bull"]["value"]) if "bull" in scen and scen["bull"]["value"] else None
    m["target_bear"] = float(scen["bear"]["value"]) if "bear" in scen and scen["bear"]["value"] else None
    m["sparkline"] = [{"date": b["date"], "close": round(b["close"], 2)} for b in bars[-60:]]
    for k, v in list(m.items()):
        if isinstance(v, float):
            m[k] = round(v, 6) if k not in ("last_close", "price_at_writing", "target_base", "target_bull",
                                            "target_bear") else v
    if m["contrib_1d_bps"] is not None:
        m["contrib_1d_bps"] = round(m["contrib_1d_bps"], 2)
    return m


def price_checks(thesis: Thesis, market: dict | None, side: str) -> dict[str, dict]:
    checks = {}
    for r in thesis.thresholds:
        ck = r["check_kind"] or "qualitative"
        out = {"check_kind": ck, "check": "not_evaluated", "observed": None, "basis": "none", "refs": []}
        if ck in ("price_close_below", "price_close_above"):
            if market is not None and r["value"]:
                level = float(r["value"])
                c = market["last_close"]
                below = ck == "price_close_below"
                name = "review level" if below else ("cover level" if side == "short" else "level")
                if (below and c < level) or (not below and c > level):
                    state = "breached"
                elif (below and c <= level * (1 + AT_RISK)) or (not below and c >= level * (1 - AT_RISK)):
                    state = "at_risk"
                else:
                    state = "ok"
                stale = " (stale price)" if market["stale"] else ""
                out.update(check=state, observed=f"close {_money(c)} on {market['last_date']} vs {name} {_money(level)}{stale}",
                           basis="price", refs=[f"obs:{r['element_id']}.check", "obs:last_close"])
        elif ck == "metric_threshold":
            out["check"] = "unverified"
        checks[r["element_id"]] = out
    return checks


def catalysts(thesis: Thesis, briefing_date: date) -> list[dict]:
    out = []
    for r in thesis.of("catalyst"):
        ed = _d(r["event_date"]) if r["event_date"] else None
        days = (ed - briefing_date).days if ed else None
        if ed is None:
            state = "undated"
        elif days < 0:
            state = "passed"
        elif days == 0:
            state = "today"
        else:
            state = "upcoming"
        out.append({"element_id": r["element_id"], "event": r["label"], "date_text": r["date_text"],
                    "event_date": r["event_date"] or None, "state": state, "days_away": days,
                    "expectation": effective_text(r), "edited": is_edited(r),
                    "review_due": state == "passed" and -days <= REVIEW_DUE_DAYS,
                    "imminent": state == "today" or (state == "upcoming" and days <= IMMINENT_DAYS),
                    "review": None})
    return out


def _when(c: dict) -> str:
    d = c["days_away"]
    if c["state"] == "today":
        return "today"
    if c["state"] == "passed":
        return f"{-d} day{'s' if -d != 1 else ''} ago"
    return f"in {d} day{'s' if d != 1 else ''}"


def compute(position: dict, thesis: Thesis, snapshot: dict, universe: dict, briefing_date) -> Observations:
    t = position["ticker"]
    bd = _d(briefing_date)
    dq: list[str] = []
    etf = universe[t].sector_etf if t in universe else None
    market = price_metrics(position, thesis, snapshot, etf, dq)
    checks = price_checks(thesis, market, position["side"])
    cats = catalysts(thesis, bd)
    feed = snapshot["news"].get(t) or {"status": "failed", "items": []}
    items: list[dict] = []

    for eid, ck in checks.items():
        if ck["check"] in ("breached", "at_risk"):
            c, lvl_txt = market["last_close"], ck["observed"].split(" vs ")[-1]
            el = thesis.by_id(eid)
            lvl = float(el["value"])
            dist = c / lvl - 1
            below = el["check_kind"] == "price_close_below"
            verb = ("is below" if below else "is above") if ck["check"] == "breached" else "is within 5% of"
            items.append({"kind": "threshold",
                          "text": f"Close {_money(c)} {verb} the {lvl_txt.split(' $')[0]} {_money(lvl)} "
                                  f"({dist * 100:+.1f}%; {eid})",
                          "refs": [eid, f"obs:{eid}.check"]})
    if market:
        etf_ret = (market["ret_1d"] - market["rel_sector_1d"]
                   if market["ret_1d"] is not None and market["rel_sector_1d"] is not None else None)
        sec = f"{etf} {_pct(etf_ret)}" if etf else "sector n/a"
        if market["idiosyncratic_move"]:
            zs = market["z_rel_sector_1d"] if abs(market["z_rel_sector_1d"] or 0) >= abs(market["z_rel_sector_5d"] or 0) else market["z_rel_sector_5d"]
            win = "1D" if zs == market["z_rel_sector_1d"] else "5D"
            flag = f"stock-specific move, {zs:+.1f} sd vs sector over {win}"
        elif market["market_move"]:
            flag = "move in line with the sector or market"
        elif market["z_rel_sector_1d"] is None:
            flag = "z-score unavailable"
        else:
            flag = "within normal range"
        items.append({"kind": "price",
                      "text": f"{_pct(market['ret_1d'])} 1D, {_pct(market['ret_5d'])} 5D; vs {sec} 1D; "
                              f"vs sector {_pct(market['rel_sector_5d'])} over 5D ({flag})",
                      "refs": ["obs:ret_1d", "obs:ret_5d", "obs:rel_sector_1d", "obs:rel_sector_5d",
                               "obs:z_rel_sector_1d"]})
    for c in cats:
        if c["state"] == "today" or c["review_due"] or c["imminent"]:
            tag = "review due" if c["review_due"] else ("today" if c["state"] == "today" else "imminent")
            items.append({"kind": "catalyst", "text": f"{c['event']} ({c['date_text']}) {_when(c)}; {tag}",
                          "refs": [c["element_id"]]})
    if feed["status"] == "failed":
        items.append({"kind": "news", "text": "News feed failed; news unavailable, not absent", "refs": []})
    else:
        n = len(feed["items"])
        items.append({"kind": "news", "text": f"{n} relevant news item{'s' if n != 1 else ''} in the last 7 days",
                      "refs": [i["id"] for i in feed["items"]]})
    for d in dq:
        items.append({"kind": "data", "text": d, "refs": []})

    values: dict[str, object] = {}
    if market:
        for k, v in market.items():
            if k != "sparkline":
                values[k] = v
    for eid, ck in checks.items():
        values[f"{eid}.check"] = ck["check"]
    values["news_status"] = feed["status"]
    values["news_count"] = len(feed.get("items", []))
    ps = (snapshot["prices"].get(t) or {}).get("status", "failed")
    return Observations(ticker=t, market=market, checks=checks, catalysts=cats, items=items, data_quality=dq,
                        values=values, price_status=ps if market else "failed", news_status=feed["status"])
