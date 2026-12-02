"""Deterministic DOCX -> thesis element extraction (ANALYTICAL_SPEC §1, contracts/thesis_elements.md).

Uses only the standard library. A thesis whose layout differs from the observed template
raises ExtractionError instead of guessing.

CLI: python -m thesis_drift.theses.extract [--docx-dir data/source/theses] [--csv data/theses/thesis_elements.csv]
Re-running rewrites source columns only; PM-editable columns and PM rows are preserved.
"""
from __future__ import annotations

import argparse
import hashlib
import re
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree as ET

from .elements import COLUMNS, read_csv_rows, write_csv_rows

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

SOURCE_COLUMNS = [
    "ticker", "element_id", "kind", "seq", "label", "source_text", "date_text",
    "source_file", "source_locator", "source_sha256",
]
# Columns extraction may set on first creation of a row (later owned by structure/PM).
EXTRACT_INITIAL = ["value", "event_date", "active", "origin", "unit"]


class ExtractionError(ValueError):
    pass


def _blocks(docx_path: Path):
    """Yield ('p', style, text) and ('tbl', rows) in document order."""
    root = ET.fromstring(zipfile.ZipFile(docx_path).read("word/document.xml"))
    body = root.find(W + "body")
    for el in body:
        if el.tag == W + "p":
            st = el.find(f"{W}pPr/{W}pStyle")
            style = st.get(W + "val") if st is not None else ""
            text = "".join(t.text or "" for t in el.iter(W + "t"))
            if text.strip():
                yield ("p", style, text)
        elif el.tag == W + "tbl":
            rows = []
            for tr in el.iter(W + "tr"):
                rows.append(["".join(t.text or "" for t in tc.iter(W + "t")) for tc in tr.iter(W + "tc")])
            yield ("tbl", rows)


_MONEY = re.compile(r"\$?(-?[\d,]+(?:\.\d+)?)")
_DATE = re.compile(r"([A-Z][a-z]{2})[a-z]*\.? (\d{1,2})(?:\s*(?:-|–|to)\s*(?:[A-Z][a-z]{2}[a-z]*\.? )?\d{1,2})?, (\d{4})")


def parse_money(text: str) -> str:
    m = _MONEY.search(text)
    if not m:
        return ""
    return _fmt_num(float(m.group(1).replace(",", "")))


def _fmt_num(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".") if x != int(x) else str(int(x))


def parse_date(text: str) -> str:
    """First calendar date in text as ISO; ranges use their first day; '' if none (e.g. 'Q1 2027')."""
    m = _DATE.search(text)
    if not m:
        return ""
    try:
        return datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%b %d %Y").date().isoformat()
    except ValueError:
        return ""


def _first_sentence(text: str) -> str:
    text = re.sub(r"^\d+\.\s*", "", text)
    m = re.match(r"(.+?\.)(\s|$)", text)
    return (m.group(1) if m else text).strip()


def extract_file(docx_path: Path) -> list[dict]:
    sha = hashlib.sha256(docx_path.read_bytes()).hexdigest()
    blocks = list(_blocks(docx_path))
    fname = docx_path.name

    def err(msg):
        raise ExtractionError(f"{fname}: {msg}")

    if len(blocks) < 4 or blocks[0][0] != "p":
        err("unexpected start of document")
    m = re.match(r"^(.*) \(([A-Z.]+)\)$", blocks[0][2].strip())
    if not m:
        err(f"title line not 'Company (TICKER)': {blocks[0][2]!r}")
    ticker = m.group(2)
    out: list[dict] = []

    def add(kind, eid, seq, label, text, locator, **extra):
        row = {c: "" for c in COLUMNS}
        row.update(ticker=ticker, element_id=eid, kind=kind, seq=str(seq), label=label, source_text=text,
                   active="true", origin="source", source_file=fname, source_locator=locator, source_sha256=sha)
        row.update({k: v for k, v in extra.items()})
        out.append(row)

    header = blocks[1][2]
    parts = [p.strip() for p in header.split("|")]
    if len(parts) != 4 or not parts[3].startswith("Written "):
        err(f"header line unexpected: {header!r}")
    add("meta", f"{ticker}-META-sector", 1, "sector", parts[1], "header line/sector")
    add("meta", f"{ticker}-META-analyst", 2, "analyst", parts[2], "header line/analyst")

    if blocks[2][0] != "tbl" or len(blocks[2][1]) != 2:
        err("header table missing")
    hdr, vals = blocks[2][1]
    expected = ["Side", "Price at writing", "Price target (base)", "Implied move", "Horizon", "Date written"]
    if hdr != expected:
        err(f"header table columns {hdr}")
    side, paw, tgt, move, horizon, written = vals
    add("meta", f"{ticker}-META-side", 3, "side", side, "header table/Side")
    add("meta", f"{ticker}-META-price_at_writing", 4, "price_at_writing", paw, "header table/Price at writing",
        value=parse_money(paw), unit="USD")
    add("meta", f"{ticker}-META-target_base", 5, "target_base", tgt, "header table/Price target (base)",
        value=parse_money(tgt), unit="USD")
    mv = re.search(r"([+-]?\d+(?:\.\d+)?)%", move)
    add("meta", f"{ticker}-META-implied_move", 6, "implied_move", move, "header table/Implied move",
        value=mv.group(1).lstrip("+") if mv else "", unit="pct")
    add("meta", f"{ticker}-META-horizon", 7, "horizon", horizon, "header table/Horizon")
    add("meta", f"{ticker}-META-date_written", 8, "date_written", written, "header table/Date written",
        event_date=parse_date(written))

    if blocks[3][0] != "p":
        err("headline paragraph missing")
    add("headline", f"{ticker}-HEAD", 1, "headline", blocks[3][2], "headline")

    section = None
    counters: dict[str, int] = {}

    def nxt(k):
        counters[k] = counters.get(k, 0) + 1
        return counters[k]

    headings = {"THESIS", "KEY DRIVERS", "WHAT WOULD BREAK IT", "UPCOMING CATALYSTS", "PRICE TARGET"}
    for blk in blocks[4:]:
        if blk[0] == "p" and blk[2].strip() in headings:
            section = blk[2].strip()
            continue
        if blk[0] == "p":
            style, text = blk[1], blk[2]
            if text.startswith("Risk control:"):
                add("risk_control", f"{ticker}-RISK", 1, "risk control", text, "Risk control")
                continue
            if text.startswith("Sources:"):
                add("sources", f"{ticker}-SRC", 1, "sources", text, "Sources")
                continue
            if section == "THESIS":
                n = nxt("SUM")
                add("summary", f"{ticker}-SUM{n}", n, f"paragraph {n}", text, f"THESIS/paragraph {n}")
            elif section == "KEY DRIVERS":
                if not re.match(r"^\d+\.\s", text):
                    err(f"driver not numbered: {text[:40]!r}")
                n = nxt("DRV")
                add("driver", f"{ticker}-DRV{n}", n, _first_sentence(text), text, f"KEY DRIVERS/{n}")
            elif section == "WHAT WOULD BREAK IT":
                if style != "ListBullet":
                    err(f"invalidation not a bullet: {text[:40]!r}")
                n = nxt("INV")
                add("invalidation", f"{ticker}-INV{n}", n, _first_sentence(text), text,
                    f"WHAT WOULD BREAK IT/bullet {n}")
            elif section == "PRICE TARGET":
                if counters.get("PT"):
                    err("more than one PRICE TARGET paragraph")
                nxt("PT")
                add("price_target", f"{ticker}-PT", 1, "price target", text, "PRICE TARGET/paragraph",
                    value=parse_money(text), unit="USD")
            else:
                err(f"paragraph outside known sections: {text[:40]!r}")
        else:
            rows = blk[1]
            if section == "UPCOMING CATALYSTS":
                if rows[0] != ["Date", "Event", "What we expect"]:
                    err(f"catalyst table header {rows[0]}")
                for r in rows[1:]:
                    n = nxt("CAT")
                    add("catalyst", f"{ticker}-CAT{n}", n, r[1], r[2], f"UPCOMING CATALYSTS/row {n}",
                        date_text=r[0], event_date=parse_date(r[0]))
            elif section == "PRICE TARGET":
                if rows[0][0] != "Case" or len(rows) != 4:
                    err("scenario table unexpected")
                for i, r in enumerate(rows[1:], 1):
                    case = r[0].strip().lower()
                    if case not in ("bull", "base", "bear"):
                        err(f"scenario case {r[0]!r}")
                    add("scenario", f"{ticker}-SCN-{case}", i, case, r[3], f"PRICE TARGET/scenario {r[0]}",
                        value=parse_money(r[1]), unit="USD")
            else:
                err(f"table outside known sections in {section}")

    kinds = [r["kind"] for r in out]
    for k, lo, hi in [("headline", 1, 1), ("summary", 1, 9), ("driver", 3, 3), ("invalidation", 5, 6),
                      ("risk_control", 1, 1), ("catalyst", 2, 5), ("scenario", 3, 3), ("price_target", 1, 1),
                      ("sources", 1, 1)]:
        c = kinds.count(k)
        if not lo <= c <= hi:
            err(f"expected {lo}-{hi} {k}, found {c}")
    return out


def extract_all(docx_dir: Path) -> list[dict]:
    rows: list[dict] = []
    for f in sorted(Path(docx_dir).glob("*.docx")):
        rows.extend(extract_file(f))
    rows.sort(key=lambda r: r["ticker"])  # stable: keeps file order within ticker
    return rows


def merge(fresh: list[dict], existing: list[dict]) -> list[dict]:
    """Rewrite source columns from fresh extraction; keep every other column and all PM rows."""
    by_id = {r["element_id"]: r for r in existing}
    merged = []
    for f in fresh:
        old = by_id.get(f["element_id"])
        if old is None:
            merged.append(f)
            continue
        row = dict(old)
        for c in SOURCE_COLUMNS:
            row[c] = f[c]
        if old.get("source_sha256") != f["source_sha256"]:
            for c in ("value", "event_date"):
                if not old.get("structured_by"):
                    row[c] = f[c]
        merged.append(row)
    fresh_ids = {f["element_id"] for f in fresh}
    pm_rows = [r for r in existing if r.get("origin") == "pm"]
    # keep PM rows directly after their ticker's source rows
    out = []
    tickers = list(dict.fromkeys(r["ticker"] for r in merged))
    for t in tickers:
        out.extend(r for r in merged if r["ticker"] == t)
        out.extend(r for r in pm_rows if r["ticker"] == t)
    lost = [r["element_id"] for r in existing if r.get("origin") == "source" and r["element_id"] not in fresh_ids]
    if lost:
        raise ExtractionError(f"source rows no longer extracted: {lost[:5]}")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--docx-dir", default="data/source/theses")
    ap.add_argument("--csv", default="data/theses/thesis_elements.csv")
    a = ap.parse_args(argv)
    fresh = extract_all(Path(a.docx_dir))
    csv_path = Path(a.csv)
    existing = read_csv_rows(csv_path) if csv_path.exists() else []
    rows = merge(fresh, existing) if existing else fresh
    write_csv_rows(csv_path, rows)
    print(f"wrote {len(rows)} rows for {len({r['ticker'] for r in rows})} tickers to {csv_path}")


if __name__ == "__main__":
    sys.exit(main())
