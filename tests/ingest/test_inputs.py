import io
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from thesis_drift.market import expected_session_date, fetch_prices
from thesis_drift.news import fetch_news
from thesis_drift.positions import load_positions
from thesis_drift.theses.elements import UniverseRow


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def test_source_positions_are_complete():
    positions = load_positions(Path("data/source/positions.csv"))
    assert len(positions) == 3
    assert len({p["ticker"] for p in positions}) == 3
    assert sum(p["side"] == "long" for p in positions) == 2


def test_position_invalid_row_fails(tmp_path):
    p = tmp_path / "positions.csv"
    p.write_text("ticker,company,side,shares,entry_date,entry_price,pct_of_nav\nUNP,Union Pacific,long,1,2026-08-20,0,6.5\n")
    with pytest.raises(ValueError, match="entry_price"):
        load_positions(p)


def test_holiday_calendar():
    assert str(expected_session_date("2026-11-12")) == "2026-11-11"
    assert str(expected_session_date("2026-11-27")) == "2026-11-25"
    assert str(expected_session_date("2026-11-30")) == "2026-11-27"


def test_price_currency_guard():
    payload = {"chart": {"result": [{"meta": {"currency": "EUR", "exchangeTimezoneName": "America/New_York"},
                                     "timestamp": [1794407400], "indicators": {"quote": [{"close": [10.0]}]}}]}}
    calls = []
    def opener(req, timeout):
        calls.append(req.full_url)
        return Response(json.dumps(payload).encode())
    series = fetch_prices(["UNP"], "2026-11-12", opener=opener, sleep=lambda _: None)["UNP"]
    assert series["status"] == "failed" and not series["bars"]
    assert "non-USD currency" in series["error"]
    assert len(calls) == 3


def test_news_relevance_dedupe_and_timestamp():
    now = datetime(2026, 11, 12, 12, tzinfo=timezone.utc)
    items = [
        ("H Orchestra sets launch - Wire", "Thu, 12 Nov 2026 10:00:00 GMT"),
        ("Hyatt Hotels announces results - Wire", "Thu, 12 Nov 2026 10:00:00 GMT"),
        ("Hyatt Hotels announces results - Wire", "Thu, 12 Nov 2026 10:00:00 GMT"),
        ("Hyatt Hotels undated update - Wire", ""),
    ]
    xml = '<rss><channel>' + ''.join(f'<item><title>{title}</title><link>https://news.google.com/a</link><pubDate>{pub}</pubDate><description>{title}</description><source url="https://wire.example">Wire</source></item>' for title,pub in items) + '</channel></rss>'
    feeds = fetch_news([{"ticker": "H"}], {"H": UniverseRow("H", "XLF", ["Hyatt Hotels"], True, "test")}, now,
                       opener=lambda req,timeout: Response(xml.encode()))
    feed = feeds["H"]
    assert feed["status"] == "ok"
    assert len(feed["items"]) == 1
    assert feed["items"][0]["url_kind"] == "google_news_redirect"
    assert feed["dropped_irrelevant"] == 2
