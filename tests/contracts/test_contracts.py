"""T-C1, T-C2: fixtures validate; interpretation schema meets strict structured-output rules."""
import json
from pathlib import Path

import jsonschema
import pytest

from thesis_drift.theses.elements import load_elements

ROOT = Path(__file__).resolve().parents[2]
C = ROOT / "docs/contracts"


def schema(name):
    s = json.loads((C / f"{name}.schema.json").read_text())
    jsonschema.Draft202012Validator.check_schema(s)
    return s


@pytest.mark.parametrize("fixture,name", [
    ("market_snapshot.example.json", "market_snapshot"),
    ("briefing.example.json", "briefing"),
    ("briefing.degraded.json", "briefing"),
])
def test_fixture_validates(fixture, name):
    data = json.loads((C / "fixtures" / fixture).read_text())
    jsonschema.validate(data, schema(name), format_checker=jsonschema.FormatChecker())


def test_thesis_csv_fixture_loads():
    theses = load_elements(C / "fixtures/thesis_elements.example.csv")
    assert set(theses) == {"UNP", "H"}
    nv = theses["UNP"]
    assert nv.by_id("UNP-INV2")["pm_text"]
    assert nv.by_id("UNP-INV-PM1")["origin"] == "pm"


def _strict(node, path="$"):
    if isinstance(node, dict):
        t = node.get("type")
        if (t == "object" or (isinstance(t, list) and "object" in t)) and "properties" in node:
            assert node.get("additionalProperties") is False, path
            assert set(node.get("required", [])) == set(node["properties"]), path
        for k, v in node.items():
            _strict(v, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _strict(v, f"{path}[{i}]")


def test_interpretation_schema_strict():
    _strict(schema("interpretation"))
