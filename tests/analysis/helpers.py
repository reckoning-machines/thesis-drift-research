"""Synthetic inputs for analysis tests."""
from datetime import date, timedelta
from pathlib import Path

from thesis_drift.theses.elements import load_elements, load_universe

ROOT = Path(__file__).resolve().parents[2]
THESES = load_elements(ROOT / "data/theses/thesis_elements.csv")
UNIVERSE = load_universe(ROOT / "data/universe.csv")
GEN = "2026-11-12T10:00:00Z"


def sessions(end="2026-11-11", n=80):
    d, out = date.fromisoformat(end), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return [x.isoformat() for x in out[::-1]]


def bars_from_returns(rets, start=100.0, end="2026-11-11"):
    days = sessions(end, len(rets) + 1)
    px, out = start, [{"date": days[0], "close": start}]
    for d, r in zip(days[1:], rets):
        px *= 1 + r
        out.append({"date": d, "close": px})
    return out


def alt(n, vol):
    """Deterministic alternating returns with sample stdev close to vol."""
    return [vol if i % 2 else -vol for i in range(n)]


def series(sym, bars, status="ok", currency="USD", splits=None):
    return {"symbol": sym, "status": status, "provider": "test", "source_url": "u", "retrieved_at": GEN,
            "currency": currency, "bars": bars, "splits": splits or [], "error": None}


def news(ticker, items=None, status="ok"):
    return {"ticker": ticker, "status": status, "provider": "test", "query": "q", "retrieved_at": GEN,
            "fetched_count": len(items or []), "dropped_irrelevant": 0, "items": items or [],
            "error": None if status != "failed" else "boom"}


def item(ticker, nid, title, excerpt=""):
    return {"id": f"{ticker}-{nid:0>10}", "ticker": ticker, "title": title, "publisher": "Wire",
            "publisher_domain": "wire.com", "url": "https://news.google.com/x", "url_kind": "google_news_redirect",
            "published_at": "2026-11-11T12:00:00Z", "retrieved_at": GEN, "excerpt": excerpt,
            "dedupe_key": title.lower(), "relevance": {"matched": ticker, "field": "title"}}


def snapshot(prices: dict, news_by: dict, briefing="2026-11-12", expected="2026-11-11"):
    return {"schema_version": "1", "briefing_date": briefing, "expected_session_date": expected,
            "observed_session_date": expected, "generated_at": GEN, "prices": prices, "news": news_by}


def position(ticker, side="long", pct=5.0, entry_date="2026-08-20", entry_price=100.0, company=None):
    return {"ticker": ticker, "company": company or ticker, "side": side, "shares": 1000, "entry_date": entry_date,
            "entry_price": entry_price, "pct_of_nav": pct}


def standard_prices(ticker, etf, stock_last=0.0, etf_last=0.0, spy_last=0.0, vol=0.015, start=100.0, n=79):
    s = alt(n, vol) + [stock_last]
    e = alt(n, vol * 0.6) + [etf_last]
    p = alt(n, vol / 2) + [spy_last]
    return {ticker: series(ticker, bars_from_returns(s, start)), etf: series(etf, bars_from_returns(e)),
            "SPY": series("SPY", bars_from_returns(p))}
