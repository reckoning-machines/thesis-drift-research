"""Daily change detection against the previous valid briefing (ANALYTICAL_SPEC §6). Deterministic; no model."""
from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path

import jsonschema

log = logging.getLogger("thesis_drift.changes")
SCHEMA_PATH = Path(__file__).resolve().parents[3] / "docs/contracts/briefing.schema.json"
TIER = {"break": 1, "challenging": 2, "unexplained": 3, "inconclusive": 4, "confirming": 5}
DRIFTING = {"break", "challenging", "unexplained"}


def load_baseline(briefings_dir, briefing_date, warnings: list | None = None) -> dict | None:
    bd = briefing_date if isinstance(briefing_date, date) else date.fromisoformat(str(briefing_date))
    d = Path(briefings_dir)
    if not d.exists():
        return None
    schema = json.loads(SCHEMA_PATH.read_text())
    candidates = []
    for f in d.glob("*.json"):
        try:
            fd = date.fromisoformat(f.stem)
        except ValueError:
            continue
        if fd < bd:
            candidates.append((fd, f))
    for fd, f in sorted(candidates, reverse=True):
        try:
            doc = json.loads(f.read_text())
            jsonschema.validate(doc, schema)
            return doc
        except Exception as e:  # invalid baseline: skip it
            msg = f"Skipped invalid previous briefing {f.name}: {type(e).__name__}"
            log.warning(msg)
            if warnings is not None:
                warnings.append(msg)
    return None


def diff(cur: dict, baseline: dict | None) -> dict:
    """cur: assembled position (status, status_basis, assumptions, evidence, catalysts). Returns the change object."""
    empty = {"drift_change": "no_baseline", "previous_status": None,
             "drift_streak": 1 if cur["status"] in DRIFTING else 0, "assumption_changes": [],
             "new_news_ids": [e["news_id"] for e in cur["evidence"]], "catalysts_passed_since_baseline": []}
    if baseline is None:
        return empty
    prev = next((p for p in baseline["positions"] if p["ticker"] == cur["ticker"]), None)
    if prev is None:
        return empty
    ps, cs = prev["status"], cur["status"]
    pd, cd = ps in DRIFTING, cs in DRIFTING
    unassessed = "llm_unavailable" in (prev["status_basis"], cur["status_basis"])
    if unassessed and "break" not in (ps, cs):
        change = "not_comparable"
    elif not pd and cd:
        change = "new"
    elif pd and cd:
        change = ("continuing" if TIER[cs] == TIER[ps] else "escalating" if TIER[cs] < TIER[ps] else "improving")
    elif pd and not cd:
        change = "resolved"
    else:
        change = "none"
    if not cd:
        streak = 0
    elif pd and change != "not_comparable":
        streak = prev["change"]["drift_streak"] + 1
    else:
        streak = 1
    prev_checks = {a["element_id"]: a["check"] for a in prev["assumptions"]}
    a_changes = [{"element_id": a["element_id"], "from": prev_checks.get(a["element_id"]), "to": a["check"]}
                 for a in cur["assumptions"] if prev_checks.get(a["element_id"]) != a["check"]]
    prev_news = {e["news_id"] for e in prev["evidence"]}
    new_news = [e["news_id"] for e in cur["evidence"] if e["news_id"] not in prev_news]
    bdate = baseline["briefing_date"]
    passed = [c["element_id"] for c in cur["catalysts"]
              if c["event_date"] and bdate <= c["event_date"] < cur["_briefing_date"]]
    return {"drift_change": change, "previous_status": ps, "drift_streak": streak, "assumption_changes": a_changes,
            "new_news_ids": new_news, "catalysts_passed_since_baseline": passed}
