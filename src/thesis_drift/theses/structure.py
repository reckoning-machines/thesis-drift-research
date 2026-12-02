"""One-time structuring of invalidation and risk-control thresholds (ANALYTICAL_SPEC §1.3, BUILD_PLAN C2).

Price levels are parsed by regex (structured_by=parser). Other invalidations are proposed by the LLM
(structured_by=llm) and checked by code. Rows already structured (structured_by set) are left alone,
so PM corrections are never overwritten. The operator expresses the BREACH condition: a reported value
that satisfies `value <operator> threshold` breaches.

CLI: python -m thesis_drift.theses.structure [--csv data/theses/thesis_elements.csv] [--tickers UNP,WCN]
"""
from __future__ import annotations

import argparse
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..analysis.llm import call_json, make_client
from .elements import UNITS, effective_text, number_in_text, read_csv_rows, write_csv_rows

REVIEW_BELOW = re.compile(r"Review below \$([\d,]+(?:\.\d+)?)")
CLOSE_ABOVE = re.compile(r"close above (?:our )?\$([\d,]+(?:\.\d+)?)", re.I)
CLOSE_BELOW = re.compile(r"close below (?:our )?\$([\d,]+(?:\.\d+)?)", re.I)


def parse_price_level(row: dict, side: str) -> dict | None:
    text = row["source_text"]
    m = REVIEW_BELOW.search(text) or CLOSE_BELOW.search(text)
    if m and (side == "long" or CLOSE_BELOW.search(text)):
        return {"check_kind": "price_close_below", "metric": "close", "operator": "<",
                "value": m.group(1).replace(",", ""), "unit": "USD"}
    m = CLOSE_ABOVE.search(text)
    if m:
        # Only a stop/cover level stated as the bullet's own condition, not a passing mention.
        if row["kind"] == "risk_control" or re.match(r"^(Close above|Price action\. A close above)", text):
            return {"check_kind": "price_close_above", "metric": "close", "operator": ">",
                    "value": m.group(1).replace(",", ""), "unit": "USD"}
    return None


SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["elements"],
    "properties": {"elements": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["element_id", "check_kind", "metric", "operator", "value", "unit", "evidence_terms", "reason"],
        "properties": {
            "element_id": {"type": "string"},
            "check_kind": {"enum": ["metric_threshold", "event", "qualitative"]},
            "metric": {"type": "string"},
            "operator": {"enum": [">", ">=", "<", "<=", ""]},
            "value": {"type": ["number", "null"]},
            "unit": {"enum": ["USD", "USD_bn", "USD_mn", "pct", "days", "count", "x", ""]},
            "evidence_terms": {"type": "string"},
            "reason": {"type": "string"},
        }}}},
}

SYSTEM = """You structure the invalidation conditions of an equity investment thesis so code can check them against news.
For each element, choose exactly one check_kind:

- metric_threshold: ONE reported number, for ONE period, of THIS company, compared with ONE threshold written in the text
  (e.g. "collection margin below 22%", "freight outlook below $6 billion").
  Set metric (snake_case), operator, value and unit. The operator states the BREACH condition: a reported value v breaches
  when `v <operator> value` is true ("below 22%" -> "<", 22).
  value must be the number exactly as written in the text. Units: USD, USD_bn, USD_mn, pct (percent or percentage points
  of margin/growth), days, count, x (multiples).
- event: anything else that a news headline could report as having happened: guidance raises or cuts, regulatory or FDA
  decisions, contract wins or losses, compound or multi-period conditions ("two quarters running", "several reporting
  companies"), ratios of two reported numbers, conditions on other companies. Leave operator "", value null, unit "".
- qualitative: no condition a news headline could plainly confirm. operator "", value null, unit "", evidence_terms "".

evidence_terms: term groups separated by ";", alternatives within a group separated by "|". Matching is case-insensitive
word-PREFIX matching within one clause of a headline, with hyphens read as spaces, so prefer short stems ("guid" matches
guide, guidance, guides). Prefix matching does not cover irregular past tenses, so list them too
("grow|grew", "fall|fell", "rise|rose"). Every group must match for the evidence to count.
- metric_threshold: a metric group (e.g. "revenue|sales"), PLUS a period group if the text names a period
  ("Q3|third quarter"), PLUS a basis group if guide vs actual matters ("guid|outlook|forecast"). Do not add a company
  group (company is checked separately).
- event: a topic group AND an occurrence group of words that say the event HAPPENED (e.g. "approv|clear" for an FDA
  approval; "delay|defer|cut|cancel" for a delay). Topic words alone are not enough. If you cannot write an
  occurrence group that a real headline would contain, use qualitative instead.
- Keep groups few (2 to 4) and alternatives realistic for news headlines.

Give a one-sentence reason. Use only the element text; do not invent thresholds."""


def check_output(data: dict, rows_by_id: dict[str, dict]) -> list[str]:
    errs = []
    got = {e["element_id"] for e in data["elements"]}
    missing = set(rows_by_id) - got
    if missing:
        errs.append(f"missing elements {sorted(missing)}")
    for e in data["elements"]:
        eid = e["element_id"]
        if eid not in rows_by_id:
            errs.append(f"{eid}: unknown element_id")
            continue
        text = rows_by_id[eid]["source_text"]
        groups = [g for g in e["evidence_terms"].split(";") if g.strip()]
        if e["check_kind"] == "metric_threshold":
            if e["value"] is None or not e["operator"] or not e["unit"] or not e["metric"]:
                errs.append(f"{eid}: metric_threshold needs metric, operator, value and unit")
            elif not number_in_text(repr(float(e["value"])), text):
                errs.append(f"{eid}: value {e['value']} does not appear as a number in the element text")
            if not groups:
                errs.append(f"{eid}: metric_threshold needs evidence_terms with a metric group")
        elif e["check_kind"] == "event":
            if len(groups) < 2:
                errs.append(f"{eid}: event needs a topic group and an occurrence group")
            if e["operator"] or e["value"] is not None:
                errs.append(f"{eid}: event must not have operator or value")
        else:
            if e["evidence_terms"]:
                errs.append(f"{eid}: qualitative must have empty evidence_terms")
        if e["unit"] not in UNITS:
            errs.append(f"{eid}: bad unit")
    return errs


def _fmt(v: float) -> str:
    return str(int(v)) if float(v) == int(v) else repr(float(v))


def structure_ticker(client, ticker: str, company: str, side: str, rows: list[dict]) -> dict[str, dict]:
    rows_by_id = {r["element_id"]: r for r in rows}
    user = (f"Company: {company} ({ticker}). Position: {side}.\nElements:\n" +
            "\n".join(f"- {r['element_id']}: {effective_text(r)}" for r in rows))
    data = call_json(client, SYSTEM, user, SCHEMA, "thesis_thresholds",
                     check=lambda d: check_output(d, rows_by_id))
    out = {}
    for e in data["elements"]:
        out[e["element_id"]] = {
            "check_kind": e["check_kind"], "metric": e["metric"] if e["check_kind"] == "metric_threshold" else "",
            "operator": e["operator"], "value": _fmt(e["value"]) if e["value"] is not None else "",
            "unit": e["unit"], "evidence_terms": e["evidence_terms"].strip(), "structured_by": "llm"}
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default="data/theses/thesis_elements.csv")
    ap.add_argument("--positions", default="data/source/positions.csv")
    ap.add_argument("--tickers", default="")
    a = ap.parse_args(argv)
    import csv
    pos = {r["ticker"]: r for r in csv.DictReader(open(a.positions, newline=""))}
    rows = read_csv_rows(Path(a.csv))
    want = set(a.tickers.split(",")) if a.tickers else set(pos)
    todo: dict[str, list[dict]] = {}
    parsed = 0
    for r in rows:
        if r["kind"] not in ("invalidation", "risk_control") or r["structured_by"] or r["ticker"] not in want:
            continue
        lvl = parse_price_level(r, pos[r["ticker"]]["side"])
        if lvl:
            r.update(lvl, structured_by="parser", evidence_terms="")
            parsed += 1
        elif r["kind"] == "invalidation":
            todo.setdefault(r["ticker"], []).append(r)
        else:
            r.update(check_kind="qualitative", structured_by="parser")
    client = make_client()
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {t: ex.submit(structure_ticker, client, t, pos[t]["company"], pos[t]["side"], rs)
                for t, rs in todo.items()}
        results = {}
        for t, f in futs.items():
            results.update(f.result())
    for r in rows:
        if r["element_id"] in results:
            r.update(results[r["element_id"]])
    write_csv_rows(Path(a.csv), rows)
    print(f"parsed {parsed} price levels; structured {len(results)} elements by LLM")


if __name__ == "__main__":
    sys.exit(main())
