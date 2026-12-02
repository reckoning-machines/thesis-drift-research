"""T-X1..T-X9: extraction, immutability, structured rows, effective text, PM rows, universe."""
import csv
from collections import Counter
from pathlib import Path

import pytest

from thesis_drift.theses.elements import (Thesis, effective_text, is_edited, load_elements, load_universe,
                                          number_in_text, read_csv_rows, validate_rows)
from thesis_drift.theses.extract import SOURCE_COLUMNS, extract_all, merge

ROOT = Path(__file__).resolve().parents[2]
DOCX = ROOT / "data/source/theses"
CSV = ROOT / "data/theses/thesis_elements.csv"


@pytest.fixture(scope="module")
def fresh():
    return extract_all(DOCX)


@pytest.fixture(scope="module")
def committed():
    return read_csv_rows(CSV)


@pytest.fixture(scope="module")
def sides():
    return {r["ticker"]: r["side"] for r in csv.DictReader(open(ROOT / "data/source/positions.csv"))}


def test_x1_research_documents_extract_with_expected_structure(fresh):
    by = Counter((r["ticker"], r["kind"]) for r in fresh)
    tickers = {r["ticker"] for r in fresh}
    assert len(tickers) == 3
    for t in tickers:
        assert by[(t, "headline")] == 1
        assert by[(t, "summary")] >= 1
        assert by[(t, "driver")] == 3
        assert 5 <= by[(t, "invalidation")] <= 6
        assert by[(t, "risk_control")] == 1
        assert 2 <= by[(t, "catalyst")] <= 5
        assert by[(t, "scenario")] == 3
        assert by[(t, "price_target")] == 1


def test_x2_unp_golden_values(fresh):
    nv = {r["element_id"]: r for r in fresh if r["ticker"] == "UNP"}
    assert nv["UNP-META-side"]["source_text"] == "Long"
    assert nv["UNP-META-price_at_writing"]["value"] == "216"
    assert nv["UNP-META-target_base"]["value"] == "243"
    assert nv["UNP-META-horizon"]["source_text"] == "9 months"
    assert nv["UNP-META-date_written"]["event_date"] == "2026-08-19"
    assert nv["UNP-CAT3"]["event_date"] == "2026-11-18"
    assert nv["UNP-SCN-bear"]["value"] == "187"


def test_x3_immutability_source_columns_match_fresh_extraction(fresh, committed):
    f = {r["element_id"]: r for r in fresh}
    src = [r for r in committed if r["origin"] == "source"]
    assert len(src) == len(fresh)
    for r in src:
        for c in SOURCE_COLUMNS:
            assert r[c] == f[r["element_id"]][c], (r["element_id"], c)


def test_x4_side_matches_positions(committed, sides):
    for r in committed:
        if r["kind"] == "meta" and r["label"] == "side":
            assert r["source_text"].lower() == sides[r["ticker"]]


def test_x5_structured_rows(committed, sides):
    assert validate_rows(committed, sides) == []
    for r in committed:
        if r["structured_by"] == "llm" and r["value"]:
            assert number_in_text(r["value"], r["source_text"]), r["element_id"]
        if r["check_kind"] == "metric_threshold":
            assert r["unit"] and r["evidence_terms"].split(";")[0].strip()
        if r["check_kind"] == "price_close_below":
            assert sides[r["ticker"]] == "long", r["element_id"]
        if r["check_kind"] == "price_close_above":
            assert sides[r["ticker"]] == "short", r["element_id"]
        if r["check_kind"] == "event" and r["evidence_terms"]:
            assert len([g for g in r["evidence_terms"].split(";") if g.strip()]) >= 2, r["element_id"]


def _row(**kw):
    base = {c: "" for c in ["ticker", "element_id", "kind", "seq", "label", "source_text", "pm_text", "pm_note",
                            "pm_updated", "active", "check_kind", "metric", "operator", "value", "unit",
                            "evidence_terms", "event_date", "date_text", "structured_by", "origin", "source_file",
                            "source_locator", "source_sha256"]}
    base.update(active="true", origin="source", seq="1")
    base.update(kw)
    return base


def test_x6_effective_text_and_edit_flags():
    r = _row(source_text="orig")
    assert effective_text(r) == "orig" and not is_edited(r)
    r["pm_text"] = "edited"
    assert effective_text(r) == "edited" and is_edited(r)


def test_x7_pm_row_and_retired_element():
    theses = load_elements(ROOT / "docs/contracts/fixtures/thesis_elements.example.csv")
    nv = theses["UNP"]
    pm = nv.by_id("UNP-INV-PM1")
    assert pm["origin"] == "pm" and pm in nv.thresholds
    t = Thesis("X", [_row(ticker="X", element_id="X-INV1", kind="invalidation", active="false")])
    assert t.thresholds == [] and len(t.rows) == 1


def test_x8_reextraction_preserves_pm_columns_and_rows(fresh, committed):
    existing = [dict(r) for r in committed]
    target = next(r for r in existing if r["element_id"] == "UNP-INV2")
    target.update(pm_text="PM text", pm_note="why", pm_updated="2026-11-10")
    pm = dict(target, element_id="UNP-INV-PM1", origin="pm", source_text="", source_file="", source_locator="",
              source_sha256="", pm_text="new", seq="9")
    existing.append(pm)
    merged = {r["element_id"]: r for r in merge(fresh, existing)}
    assert merged["UNP-INV2"]["pm_text"] == "PM text" and merged["UNP-INV2"]["pm_note"] == "why"
    assert merged["UNP-INV2"]["check_kind"] == target["check_kind"]
    assert "UNP-INV-PM1" in merged


def test_x9_universe(sides):
    u = load_universe(ROOT / "data/universe.csv")
    assert set(u) == set(sides)
    assert {t for t, r in u.items() if r.ambiguous_ticker} == {"H"}
    assert all(r.aliases and r.sector_etf for r in u.values())
