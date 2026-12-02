"""Build and publishable-artifact orchestration for the morning briefing."""

import argparse
import hashlib
import json
import shutil
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from jsonschema import Draft202012Validator, FormatChecker

from thesis_drift.market import expected_session_date, fetch_prices
from thesis_drift.news import fetch_news
from thesis_drift.positions import load_positions


ROOT = Path(__file__).resolve().parents[2]
SCHEMAS = ROOT / "docs" / "contracts"


def validate(document: dict, name: str) -> None:
    schema = json.loads((SCHEMAS / name).read_text())
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(document)


def _dump(path: Path, document: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2, ensure_ascii=False, allow_nan=False) + "\n")


def build_snapshot(positions, universe, briefing_date: date | str) -> dict:
    day = date.fromisoformat(briefing_date) if isinstance(briefing_date, str) else briefing_date
    symbols = list(dict.fromkeys([p["ticker"] for p in positions] + ["SPY"] +
                                 [universe[p["ticker"]].sector_etf for p in positions]))
    prices = fetch_prices(symbols, day)
    news = fetch_news(positions, universe, datetime.now(timezone.utc))
    observed = [series["bars"][-1]["date"] for series in prices.values() if
                series["status"] != "failed" and series["bars"]]
    snapshot = {"schema_version": "1", "briefing_date": day.isoformat(),
                "expected_session_date": expected_session_date(day).isoformat(),
                "observed_session_date": max(observed) if observed else None,
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "prices": prices, "news": news}
    validate(snapshot, "market_snapshot.schema.json")
    return snapshot


def generate(briefing_date: date, out: Path, *, llm: bool = True, snapshot_path: Path | None = None) -> dict:
    from thesis_drift.theses.elements import csv_sha256, load_elements, load_universe
    from thesis_drift.analysis.changes import load_baseline
    from thesis_drift.analysis.briefing import build_briefing

    positions = load_positions(ROOT / "data/source/positions.csv")
    universe = load_universe(ROOT / "data/universe.csv")
    tickers = {p["ticker"] for p in positions}
    if set(universe) != tickers:
        raise ValueError("universe.csv tickers differ from positions.csv")
    thesis_path = ROOT / "data/theses/thesis_elements.csv"
    theses = load_elements(thesis_path, {p["ticker"]: p["side"] for p in positions})
    if set(theses) != tickers:
        raise ValueError("thesis CSV tickers differ from positions.csv")
    if snapshot_path is None:
        snapshot = build_snapshot(positions, universe, briefing_date)
    else:
        snapshot = json.loads(snapshot_path.read_text())
        validate(snapshot, "market_snapshot.schema.json")
        if snapshot["briefing_date"] != briefing_date.isoformat():
            raise ValueError("snapshot and briefing dates differ")
    baseline = load_baseline(ROOT / "data/briefings", briefing_date)
    briefing = build_briefing(positions, theses, universe, snapshot, baseline,
                             briefing_date, csv_sha256(thesis_path), llm=llm)
    validate(briefing, "briefing.schema.json")
    if len(briefing["positions"]) != len(positions) or {p["ticker"] for p in briefing["positions"]} != tickers:
        raise ValueError("briefing does not include every position exactly once")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    for source in (ROOT / "site").iterdir():
        if source.is_file():
            shutil.copy2(source, out / source.name)
    if snapshot_path is not None:
        index = out / "index.html"
        index.write_text(index.read_text().replace('<html lang="en">', '<html lang="en" data-replay="true">'))
    _dump(out / "data/briefing.json", briefing)
    (out / "data").mkdir(exist_ok=True)
    shutil.copy2(thesis_path, out / "data/thesis_elements.csv")
    _dump(ROOT / "build/snapshot.json", snapshot)
    return briefing


def _live(url: str) -> dict:
    link = url.rstrip("/") + "/data/briefing.json?ts=" + str(int(time.time() * 1000))
    with urlopen(Request(link, headers={"Cache-Control": "no-cache", "Accept": "application/json",
                                        "User-Agent": "Mozilla/5.0 ThesisDrift/1.0"}), timeout=15) as response:
        doc = json.load(response)
    validate(doc, "briefing.schema.json")
    return doc


def check_live(url: str, briefing_date: date) -> bool:
    try:
        return _live(url)["briefing_date"] == briefing_date.isoformat()
    except (OSError, ValueError, KeyError, json.JSONDecodeError):
        return False


def verify_live(url: str, built: Path, *, attempts: int = 6, delay: int = 10) -> bool:
    desired = json.loads((Path(built) / "data/briefing.json").read_text())
    validate(desired, "briefing.schema.json")
    for attempt in range(attempts):
        try:
            served = _live(url)
            if (served["briefing_date"], served["generated_at"]) == (desired["briefing_date"], desired["generated_at"]):
                receipt = {"briefing_date": desired["briefing_date"],
                           "generated_at": desired["generated_at"],
                           "sha256": hashlib.sha256((Path(built) / "data/briefing.json").read_bytes()).hexdigest(),
                           "verified_at": datetime.now(timezone.utc).isoformat(), "url": url}
                _dump(ROOT / "build/verified.json", receipt)
                return True
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            pass
        if attempt + 1 < attempts:
            time.sleep(delay)
    return False


def record(briefing_date: date, built: Path) -> None:
    built = Path(built)
    receipt = json.loads((ROOT / "build/verified.json").read_text())
    briefing_path = built / "data/briefing.json"
    briefing = json.loads(briefing_path.read_text())
    snapshot = json.loads((ROOT / "build/snapshot.json").read_text())
    if receipt["sha256"] != hashlib.sha256(briefing_path.read_bytes()).hexdigest() or receipt["briefing_date"] != briefing_date.isoformat() or briefing["briefing_date"] != briefing_date.isoformat() or snapshot["briefing_date"] != briefing_date.isoformat():
        raise ValueError("record refused: no matching live verification receipt")
    _dump(ROOT / "data/market" / f"{briefing_date}.json", snapshot)
    _dump(ROOT / "data/briefings" / f"{briefing_date}.json", briefing)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Thesis Drift morning pipeline")
    parser.add_argument("command", nargs="?", default="generate", choices=["generate", "check-live", "verify-live", "record"])
    parser.add_argument("--briefing-date")
    parser.add_argument("--out", default="build/site")
    parser.add_argument("--built", default="build/site")
    parser.add_argument("--url")
    parser.add_argument("--no-llm", action="store_true")
    parser.add_argument("--snapshot", type=Path, help="Replay a saved market snapshot")
    args = parser.parse_args(argv)
    day = date.fromisoformat(args.briefing_date) if args.briefing_date else datetime.now(ZoneInfo("America/New_York")).date()
    if args.command == "generate":
        briefing = generate(day, Path(args.out), llm=not args.no_llm, snapshot_path=args.snapshot)
        print(f"Generated {briefing['briefing_date']} briefing: {len(briefing['positions'])} positions")
        return 0
    if args.command == "check-live":
        if not args.url:
            parser.error("--url required")
        return 0 if check_live(args.url, day) else 1
    if args.command == "verify-live":
        if not args.url:
            parser.error("--url required")
        return 0 if verify_live(args.url, Path(args.built)) else 1
    record(day, Path(args.built))
    print(f"Recorded verified {day} briefing")
    return 0


if __name__ == "__main__":
    sys.exit(main())
