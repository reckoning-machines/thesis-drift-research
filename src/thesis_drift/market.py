"""Daily US close ingestion. The source is a best-effort public Yahoo chart feed."""

import json
import time
from datetime import date, datetime, timezone
from urllib.parse import quote
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


NYSE_HOLIDAYS = {
    date.fromisoformat(d) for d in (
        "2026-11-26", "2026-12-25", "2027-01-01", "2027-01-18",
        "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18",
        "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
    )
}


def expected_session_date(briefing_date: date | str) -> date:
    day = date.fromisoformat(briefing_date) if isinstance(briefing_date, str) else briefing_date
    if not date(2026, 11, 1) <= day <= date(2027, 12, 31):
        raise ValueError("briefing date outside the supported NYSE holiday table")
    from datetime import timedelta
    day -= timedelta(days=1)
    while day.weekday() >= 5 or day in NYSE_HOLIDAYS:
        day -= timedelta(days=1)
    return day


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _series(symbol: str, briefing_date: date, expected: date, payload: dict, url: str) -> dict:
    result = payload["chart"]["result"]
    if not result:
        raise ValueError("provider returned no chart result")
    chart = result[0]
    meta = chart.get("meta") or {}
    currency = meta.get("currency")
    if currency != "USD":
        raise ValueError(f"non-USD currency {currency}")
    tz = ZoneInfo(meta.get("exchangeTimezoneName") or "America/New_York")
    closes = chart["indicators"]["quote"][0]["close"]
    volumes = chart["indicators"]["quote"][0].get("volume", [])
    bars = []
    for i, timestamp in enumerate(chart.get("timestamp") or []):
        session = datetime.fromtimestamp(timestamp, tz).date()
        close = closes[i]
        if session >= briefing_date or close is None or close <= 0:
            continue
        volume = volumes[i] if i < len(volumes) else None
        bars.append({"date": session.isoformat(), "close": float(close),
                     "volume": int(volume) if volume is not None else None})
    bars = sorted({bar["date"]: bar for bar in bars}.values(), key=lambda bar: bar["date"])
    if not bars:
        raise ValueError("no completed daily bars")
    splits = []
    for item in (chart.get("events") or {}).get("splits", {}).values():
        day = datetime.fromtimestamp(item["date"], tz).date()
        if day < briefing_date:
            splits.append({"date": day.isoformat(), "ratio": item.get("splitRatio") or
                           f"{item.get('numerator')}:{item.get('denominator')}"})
    status = "partial" if len(bars) < 61 or bars[-1]["date"] < expected.isoformat() else "ok"
    return {"symbol": symbol, "status": status, "provider": "yahoo_chart_v8",
            "source_url": url, "retrieved_at": _now(), "currency": currency,
            "bars": bars, "splits": sorted(splits, key=lambda x: x["date"]), "error": None}


def fetch_prices(symbols, briefing_date: date | str, *, opener=None, sleep=time.sleep) -> dict[str, dict]:
    day = date.fromisoformat(briefing_date) if isinstance(briefing_date, str) else briefing_date
    expected = expected_session_date(day)
    opener = opener or urlopen
    result = {}
    for index, symbol in enumerate(dict.fromkeys(symbols)):
        if index:
            sleep(0.5)
        url = f"https://query2.finance.yahoo.com/v8/finance/chart/{quote(symbol)}?range=1y&interval=1d&events=split"
        error = "unknown provider failure"
        for attempt in range(3):
            if attempt:
                sleep((2, 6)[attempt - 1])
            try:
                req = Request(url, headers={"User-Agent": "Mozilla/5.0 ThesisDrift/1.0",
                                            "Accept": "application/json"})
                with opener(req, timeout=15) as response:
                    payload = json.load(response)
                result[symbol] = _series(symbol, day, expected, payload, url)
                break
            except (OSError, ValueError, KeyError, TypeError, IndexError, json.JSONDecodeError) as exc:
                error = f"{type(exc).__name__}: {exc}"[:240]
        else:
            result[symbol] = {"symbol": symbol, "status": "failed", "provider": "yahoo_chart_v8",
                              "source_url": url, "retrieved_at": _now(), "currency": None,
                              "bars": [], "splits": [], "error": error}
    return result
