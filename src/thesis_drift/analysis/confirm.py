"""Confirmation runs that can never overwrite a production briefing.

Each run is written to build/runs/<UTC stamp>-<status>/ with briefing.json, snapshot.json and run.json
(status, analysed count, failures, API usage). Status is `complete` only when every position was analysed by
the model and the briefing validates; otherwise `partial` or `failed`. Partial runs are diagnostic artifacts:
their per-position interpretations are kept in place and are never merged into another run's briefing.

--promote copies a complete run's briefing.json and the thesis CSV into build/site/data/; it refuses anything
that is not complete. Ingestion uses the pipeline's public build_snapshot (Codex).

Run: python -m thesis_drift.analysis.confirm --briefing-date YYYY-MM-DD [--promote]
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from ..theses.elements import csv_sha256, load_elements, load_universe
from . import llm
from .briefing import build_briefing
from .changes import load_baseline

ROOT = Path(__file__).resolve().parents[3]


def classify(doc: dict) -> tuple[str, list[str]]:
    failed = [p["ticker"] for p in doc["positions"] if p["llm_status"] != "ok"]
    if not failed:
        return "complete", failed
    return ("failed" if len(failed) == len(doc["positions"]) else "partial"), failed


def run(briefing_date: date, promote: bool = False) -> Path:
    from ..pipeline import build_snapshot
    from ..positions import load_positions
    positions = load_positions(ROOT / "data/source/positions.csv")
    universe = load_universe(ROOT / "data/universe.csv")
    csv_path = ROOT / "data/theses/thesis_elements.csv"
    theses = load_elements(csv_path, {p["ticker"]: p["side"] for p in positions})
    snapshot = build_snapshot(positions, universe, briefing_date)
    baseline = load_baseline(ROOT / "data/briefings", briefing_date)
    doc = build_briefing(positions, theses, universe, snapshot, baseline, briefing_date, csv_sha256(csv_path))
    status, failed = classify(doc)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = ROOT / "build/runs" / f"{stamp}-{status}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "briefing.json").write_text(json.dumps(doc, indent=1))
    (out / "snapshot.json").write_text(json.dumps(snapshot, indent=1))
    meta = {"status": status, "briefing_date": doc["briefing_date"], "generated_at": doc["generated_at"],
            "model": doc["model"], "prompt_version": doc["prompt_version"],
            "analysed": len(doc["positions"]) - len(failed), "positions": len(doc["positions"]),
            "not_analysed": failed, "quota_exhausted": llm.QUOTA_EXHAUSTED.is_set(),
            "usage": dict(llm.USAGE), "usage_summary": llm.usage_summary(), "promoted": False,
            "note": ("diagnostic only: do not deploy or merge" if status != "complete" else "eligible for promotion")}
    if promote:
        if status != "complete":
            print(f"refusing to promote a {status} run ({len(failed)} positions not analysed)", file=sys.stderr)
        else:
            site = ROOT / "build/site/data"
            site.mkdir(parents=True, exist_ok=True)
            shutil.copy2(out / "briefing.json", site / "briefing.json")
            shutil.copy2(csv_path, site / "thesis_elements.csv")
            meta["promoted"] = True
    (out / "run.json").write_text(json.dumps(meta, indent=1))
    print(f"{status}: {meta['analysed']}/{meta['positions']} analysed; {meta['usage_summary']}; saved to {out}")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--briefing-date", required=True)
    ap.add_argument("--promote", action="store_true")
    a = ap.parse_args(argv)
    run(date.fromisoformat(a.briefing_date), a.promote)
    return 0


if __name__ == "__main__":
    sys.exit(main())
