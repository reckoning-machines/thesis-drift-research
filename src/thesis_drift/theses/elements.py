"""Canonical thesis CSV and universe loading/validation (contracts/thesis_elements.md, contracts/universe.md)."""
from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import dataclass, field
from pathlib import Path

COLUMNS = [
    "ticker", "element_id", "kind", "seq", "label", "source_text", "pm_text", "pm_note", "pm_updated",
    "active", "check_kind", "metric", "operator", "value", "unit", "evidence_terms", "event_date",
    "date_text", "structured_by", "origin", "source_file", "source_locator", "source_sha256",
]
KINDS = {"meta", "headline", "summary", "driver", "invalidation", "risk_control", "catalyst", "scenario",
         "price_target", "sources"}
CHECK_KINDS = {"", "price_close_above", "price_close_below", "metric_threshold", "event", "qualitative"}
OPERATORS = {"", ">", ">=", "<", "<="}
UNITS = {"", "USD", "USD_bn", "USD_mn", "pct", "days", "count", "x"}
UNIVERSE_COLUMNS = ["ticker", "sector_etf", "aliases", "ambiguous_ticker", "rationale"]


class ThesisCSVError(ValueError):
    pass


def read_csv_rows(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != COLUMNS:
            raise ThesisCSVError(f"{path}: header must be exactly {COLUMNS}")
        return [dict(r) for r in reader]


def write_csv_rows(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNS, lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({c: r.get(c, "") for c in COLUMNS})
    path.write_text(buf.getvalue(), encoding="utf-8")


def csv_sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def number_in_text(value: str, text: str) -> bool:
    """True if the numeric value appears as a number token in text (commas ignored)."""
    try:
        v = float(value)
    except ValueError:
        return False
    for tok in re.findall(r"\d[\d,]*(?:\.\d+)?", text):
        try:
            if abs(float(tok.replace(",", "")) - v) < 1e-9:
                return True
        except ValueError:
            continue
    return False


def effective_text(row: dict) -> str:
    return row["pm_text"] if row.get("pm_text") else row["source_text"]


def is_edited(row: dict) -> bool:
    return bool(row.get("pm_text")) or row.get("structured_by") == "pm" or row.get("active") == "false"


@dataclass
class Thesis:
    ticker: str
    rows: list[dict] = field(default_factory=list)

    @property
    def active(self) -> list[dict]:
        return [r for r in self.rows if r["active"] == "true"]

    def of(self, kind: str) -> list[dict]:
        return sorted((r for r in self.active if r["kind"] == kind), key=lambda r: int(r["seq"] or 0))

    def one(self, kind: str) -> dict | None:
        rs = self.of(kind)
        return rs[0] if rs else None

    def meta(self, name: str) -> dict | None:
        for r in self.rows:
            if r["kind"] == "meta" and r["label"] == name:
                return r
        return None

    def meta_value(self, name: str) -> float | None:
        r = self.meta(name)
        try:
            return float(r["value"]) if r and r["value"] != "" else None
        except ValueError:
            return None

    @property
    def ids(self) -> set[str]:
        return {r["element_id"] for r in self.active}

    def by_id(self, eid: str) -> dict | None:
        for r in self.rows:
            if r["element_id"] == eid:
                return r
        return None

    @property
    def thresholds(self) -> list[dict]:
        return [r for r in self.active if r["kind"] in ("invalidation", "risk_control")]


def validate_rows(rows: list[dict], position_sides: dict[str, str] | None = None) -> list[str]:
    errors = []
    seen = set()
    for i, r in enumerate(rows, start=2):
        eid = r["element_id"]
        where = f"row {i} ({eid})"
        if eid in seen:
            errors.append(f"{where}: duplicate element_id")
        seen.add(eid)
        if r["kind"] not in KINDS:
            errors.append(f"{where}: bad kind {r['kind']!r}")
        if r["origin"] not in ("source", "pm"):
            errors.append(f"{where}: bad origin")
        if r["origin"] == "pm":
            if not re.search(r"-PM\d+$", eid):
                errors.append(f"{where}: PM row id must end -PM<n>")
            if r["source_text"] or r["source_file"] or r["source_sha256"]:
                errors.append(f"{where}: PM row has source columns")
        if r["active"] not in ("true", "false"):
            errors.append(f"{where}: active must be true/false")
        if r["check_kind"] not in CHECK_KINDS:
            errors.append(f"{where}: bad check_kind")
        if r["operator"] not in OPERATORS:
            errors.append(f"{where}: bad operator")
        if r["unit"] not in UNITS:
            errors.append(f"{where}: bad unit")
        if r["structured_by"] not in ("", "parser", "llm", "pm"):
            errors.append(f"{where}: bad structured_by")
        if r["value"]:
            try:
                float(r["value"])
            except ValueError:
                errors.append(f"{where}: value not a number")
        for dcol in ("event_date", "pm_updated"):
            if r[dcol] and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", r[dcol]):
                errors.append(f"{where}: {dcol} not ISO date")
        ck = r["check_kind"]
        if ck in ("price_close_above", "price_close_below", "metric_threshold"):
            if not r["operator"] or not r["value"]:
                errors.append(f"{where}: {ck} needs operator and value")
        if ck == "metric_threshold" and (not r["unit"] or not r["evidence_terms"]):
            errors.append(f"{where}: metric_threshold needs unit and evidence_terms")
        if r["structured_by"] == "llm" and r["value"] and r["kind"] in ("invalidation", "risk_control"):
            if not number_in_text(r["value"], r["source_text"]):
                errors.append(f"{where}: llm value {r['value']} not in source_text")
    by_t: dict[str, list[dict]] = {}
    for r in rows:
        by_t.setdefault(r["ticker"], []).append(r)
    for t, rs in by_t.items():
        kinds = [r["kind"] for r in rs if r["active"] == "true"]
        if kinds.count("headline") != 1:
            errors.append(f"{t}: needs exactly one headline")
        if "driver" not in kinds or "invalidation" not in kinds:
            errors.append(f"{t}: needs a driver and an invalidation")
        labels = {r["label"]: r for r in rs if r["kind"] == "meta"}
        if "side" not in labels or "price_at_writing" not in labels:
            errors.append(f"{t}: needs meta side and price_at_writing")
        elif position_sides and t in position_sides:
            if labels["side"]["source_text"].strip().lower() != position_sides[t]:
                errors.append(f"{t}: thesis side {labels['side']['source_text']} != positions.csv {position_sides[t]}")
    if position_sides:
        for t in position_sides:
            if t not in by_t:
                errors.append(f"{t}: no thesis rows")
    return errors


def load_elements(path: Path, position_sides: dict[str, str] | None = None) -> dict[str, Thesis]:
    rows = read_csv_rows(Path(path))
    errors = validate_rows(rows, position_sides)
    if errors:
        raise ThesisCSVError("; ".join(errors[:20]))
    out: dict[str, Thesis] = {}
    for r in rows:
        out.setdefault(r["ticker"], Thesis(r["ticker"])).rows.append(r)
    return out


@dataclass
class UniverseRow:
    ticker: str
    sector_etf: str
    aliases: list[str]
    ambiguous_ticker: bool
    rationale: str


def load_universe(path: Path) -> dict[str, UniverseRow]:
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != UNIVERSE_COLUMNS:
            raise ThesisCSVError(f"{path}: header must be exactly {UNIVERSE_COLUMNS}")
        out = {}
        for r in reader:
            aliases = [a.strip() for a in r["aliases"].split("|") if a.strip()]
            if not aliases:
                raise ThesisCSVError(f"{path}: {r['ticker']} has no aliases")
            if r["ambiguous_ticker"] not in ("true", "false"):
                raise ThesisCSVError(f"{path}: {r['ticker']} ambiguous_ticker must be true/false")
            if r["ticker"] in out:
                raise ThesisCSVError(f"{path}: duplicate {r['ticker']}")
            out[r["ticker"]] = UniverseRow(r["ticker"], r["sector_etf"].strip(), aliases,
                                           r["ambiguous_ticker"] == "true", r["rationale"])
        return out
