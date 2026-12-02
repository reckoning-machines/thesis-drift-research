import json
import copy
from pathlib import Path

import pytest

from thesis_drift import pipeline


def test_full_book_generation_from_snapshot(monkeypatch, tmp_path):
    from thesis_drift.positions import load_positions
    from thesis_drift.theses.elements import load_universe
    positions = load_positions("data/source/positions.csv")
    universe = load_universe("data/universe.csv")
    fixture = json.loads(Path("docs/contracts/fixtures/market_snapshot.example.json").read_text())
    base = next(s for s in fixture["prices"].values() if s["bars"])
    symbols = {p["ticker"] for p in positions} | {"SPY"} | {u.sector_etf for u in universe.values()}
    prices = {}
    for symbol in symbols:
        prices[symbol] = copy.deepcopy(base)
        prices[symbol]["symbol"] = symbol
    news = {}
    for p in positions:
        news[p["ticker"]] = {"ticker": p["ticker"], "status": "failed", "provider": "google_news_rss",
                              "query": p["ticker"], "retrieved_at": fixture["generated_at"],
                              "fetched_count": 0, "dropped_irrelevant": 0, "items": [], "error": "test feed failure"}
    snapshot = {**fixture, "prices": prices, "news": news}
    pipeline.validate(snapshot, "market_snapshot.schema.json")
    monkeypatch.setattr(pipeline, "build_snapshot", lambda *args: snapshot)
    output = tmp_path / "site"
    briefing = pipeline.generate(__import__("datetime").date(2026, 11, 12), output, llm=False)
    assert len(briefing["positions"]) == 3
    assert (output / "index.html").exists()
    assert (output / "data/briefing.json").exists()
    assert (output / "data/thesis_elements.csv").exists()
    pipeline.validate(json.loads((output / "data/briefing.json").read_text()), "briefing.schema.json")


def test_record_requires_live_receipt(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "ROOT", tmp_path)
    with pytest.raises(FileNotFoundError):
        pipeline.record(__import__("datetime").date(2026, 11, 12), tmp_path / "site")
