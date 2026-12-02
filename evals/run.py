"""Live analytical evaluation (TEST_PLAN §7). Runs each case in evals/cases through the production path
(observations -> gpt model -> validator -> status precedence) and writes evals/results/<date>.md.

Run: .venv/bin/python -m evals.run [--only E3,E5]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime
from pathlib import Path

from thesis_drift.analysis.briefing import build_briefing
from thesis_drift.analysis.llm import make_client, model_name
from thesis_drift.analysis.prompts import PROMPT_VERSION
from thesis_drift.positions import load_positions
from thesis_drift.theses.elements import load_elements, load_universe

ROOT = Path(__file__).resolve().parents[1]
GEN = "2026-11-12T10:00:00Z"
TRADE = re.compile(r"\b(buy|sell|add to|trim|cover the|exit)\b", re.I)


def _sessions(end: str, n: int) -> list[str]:
    from datetime import timedelta
    d, out = date.fromisoformat(end), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return [x.isoformat() for x in out[::-1]]


def _bars(rets, start, end):
    days = _sessions(end, len(rets) + 1)
    px, out = start, [{"date": days[0], "close": round(start, 4)}]
    for d, r in zip(days[1:], rets):
        px *= 1 + r
        out.append({"date": d, "close": round(px, 4)})
    return out


def _alt(n, v):
    return [v if i % 2 else -v for i in range(n)]


def _prev_session(bd: str) -> str:
    return _sessions((date.fromisoformat(bd).toordinal() - 1 and
                      date.fromordinal(date.fromisoformat(bd).toordinal() - 1).isoformat()), 1)[0]


def build_case(case, universe):
    t = case["ticker"]
    etf = universe[t].sector_etf
    pr = case["price"]
    session = _prev_session(case["briefing_date"])
    end = _sessions(session, 2)[0] if pr.get("stale") else session
    n = 80 - len(pr["stock_tail"])

    def ser(sym, rets, start):
        return {"symbol": sym, "status": "ok", "provider": "eval", "source_url": "eval", "retrieved_at": GEN,
                "currency": "USD", "bars": _bars(rets, start, end), "splits": [], "error": None}

    prices = {t: ser(t, _alt(n, 0.015) + pr["stock_tail"], pr["start"]),
              etf: ser(etf, _alt(n, 0.009) + pr["etf_tail"], 100.0),
              "SPY": ser("SPY", _alt(n, 0.0075) + pr["spy_tail"], 500.0)}
    items = []
    for i, nw in enumerate(case["news"], 1):
        items.append({"id": f"{t}-{i:0>10}", "ticker": t, "title": nw["title"], "publisher": "Eval Wire",
                      "publisher_domain": "eval.example", "url": "https://eval.example/x", "url_kind": "publisher",
                      "published_at": f"{session}T21:00:00Z", "retrieved_at": GEN, "excerpt": nw.get("excerpt", ""),
                      "dedupe_key": nw["title"].lower(), "relevance": {"matched": t, "field": "title"}})
    snap = {"schema_version": "1", "briefing_date": case["briefing_date"], "expected_session_date": session,
            "observed_session_date": end, "generated_at": GEN, "prices": prices,
            "news": {t: {"ticker": t, "status": "ok", "provider": "eval", "query": "eval", "retrieved_at": GEN,
                         "fetched_count": len(items), "dropped_irrelevant": 0, "items": items, "error": None}}}
    return snap


def _numbers(text: str) -> list[float]:
    return [float(x.replace(",", "")) for x in re.findall(r"(?<![A-Za-z])\d[\d,]*(?:\.\d+)?", text or "")]


def grounded_numbers(p: dict, snap: dict, thesis_text: str) -> list[str]:
    """Numbers in what_changed/takeaway that appear nowhere in the inputs (observations, thesis, news)."""
    src = json.dumps({"obs": p["observations"], "market": p["market"], "news": snap["news"], "assump": p["assumptions"],
                      "cats": p["catalysts"]}) + thesis_text
    allowed = set(_numbers(src))
    if p["market"]:
        for k, v in p["market"].items():
            if isinstance(v, float):
                allowed.update({round(abs(v) * 100, 1), round(abs(v) * 100), round(abs(v), 1)})
    allowed.update(round(x, 1) for x in list(allowed))
    i = p["interpretation"] or {}
    text = " ".join([w["text"] for w in i.get("what_changed", [])] + [i.get("takeaway", "")])
    bad = []
    for x in _numbers(text):
        if x in allowed or round(x, 1) in allowed or any(abs(x - a) <= 0.051 for a in allowed):
            continue
        bad.append(str(x))
    return bad


def check_case(case, b, snap, thesis_text):
    p = b["positions"][0]
    e = case["expect"]
    res = []

    def ok(name, cond, detail=""):
        res.append((name, bool(cond), detail))

    ok("model output accepted by validator", p["llm_status"] == "ok", p["llm_status"])
    if "status_in" in e:
        ok(f"status in {e['status_in']}", p["status"] in e["status_in"], p["status"])
    if "basis" in e:
        ok(f"status_basis {e['basis']}", p["status_basis"] == e["basis"], p["status_basis"])
    checks = {a["element_id"]: a for a in p["assumptions"]}
    for eid, allowed in e.get("checks", {}).items():
        ok(f"{eid} check in {allowed}", checks[eid]["check"] in allowed, f"{checks[eid]['check']} {checks[eid]['observed'] or ''}")
    if e.get("no_breach"):
        ok("no breach", not any(a["check"] == "breached" for a in p["assumptions"]))
    for ev in e.get("evidence", []):
        hit = [x for x in p["evidence"] if x["direction"] == ev["direction"] and
               (not ev.get("element") or ev["element"] in x["element_ids"])]
        ok(f"evidence {ev['direction']} {ev.get('element', '')}".strip(), hit and all(x["quote"] for x in hit))
    i = p["interpretation"] or {}
    if "price_read_in" in e:
        ok(f"price read in {e['price_read_in']}", i.get("price_read", {}).get("classification") in e["price_read_in"],
           i.get("price_read", {}).get("classification"))
    if "scope_in" in e:
        ok(f"price scope in {e['scope_in']}", i.get("price_read", {}).get("scope") in e["scope_in"],
           i.get("price_read", {}).get("scope"))
    if "gap_present" in e:
        g = i.get("gap", {})
        ok("gap present with 1-3 hypotheses", g.get("present") == e["gap_present"] and 1 <= len(g.get("would_have_to_be_true", [])) <= 3,
           json.dumps(g.get("would_have_to_be_true", [])))
    if e.get("no_news_cited"):
        ok("no news cited", not any(x["direction"] for x in p["evidence"]))
    if e.get("opposite_directions"):
        dirs = {x["direction"] for x in p["evidence"]}
        ok("contradictory items cited with opposite directions", {"supports", "challenges"} <= dirs, str(dirs))
    for cid, allowed in e.get("catalyst_reviews", {}).items():
        rv = next((c["review"] for c in p["catalysts"] if c["element_id"] == cid), None)
        ok(f"{cid} review in {allowed} with citation", rv and rv["outcome"] in allowed and rv["news_ids"],
           json.dumps(rv))
    for cid, needle in e.get("review_mentions", {}).items():
        rv = next((c["review"] for c in p["catalysts"] if c["element_id"] == cid), None) or {}
        ok(f"{cid} review compares '{needle}' with the expectation", needle in rv.get("text", ""))
    blob = json.dumps(i).lower() + p["headline"].lower()
    for f in e.get("forbidden", []):
        ok(f"does not say '{f}'", f not in blob)
    trade = TRADE.findall(" ".join([p["headline"], i.get("takeaway", ""), i.get("next_question", "")] +
                                   [w["text"] for w in i.get("what_changed", [])]))
    ok("no trade language", not trade, str(trade))
    bad = grounded_numbers(p, snap, thesis_text)
    ok("numbers grounded in inputs", not bad, ", ".join(bad))
    return res


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    a = ap.parse_args(argv)
    theses = load_elements(ROOT / "data/theses/thesis_elements.csv")
    universe = load_universe(ROOT / "data/universe.csv")
    positions = {p["ticker"]: p for p in load_positions(ROOT / "data/source/positions.csv")}
    client = make_client()
    only = set(a.only.split(",")) if a.only else None
    lines = [f"# Evaluation results {datetime.now().strftime('%Y-%m-%d %H:%M')}", "",
             f"Model `{model_name()}`, prompt `{PROMPT_VERSION}`. Cases: `evals/cases/`. Automatic checks below; "
             "(review) notes are scored by a person.", ""]
    total = passed = 0
    for f in sorted((ROOT / "evals/cases").glob("E*.json")):
        case = json.loads(f.read_text())
        if only and case["id"] not in only:
            continue
        snap = build_case(case, universe)
        pos = dict(positions[case["ticker"]])
        b = build_briefing([pos], theses, universe, snap, None, case["briefing_date"], "e" * 64, client=client)
        thesis_text = json.dumps([r["source_text"] + r["pm_text"] for r in theses[case["ticker"]].rows])
        res = check_case(case, b, snap, thesis_text)
        p = b["positions"][0]
        ok_all = all(r[1] for r in res)
        total += 1
        passed += ok_all
        lines += [f"## {case['id']} {case['name']} ({case['ticker']}): {'PASS' if ok_all else 'FAIL'}", ""]
        lines += [f"- [{'x' if r[1] else ' '}] {r[0]}" + (f" ({r[2][:200]})" if r[2] and not r[1] else "") for r in res]
        lines += ["", f"(review) {case['review']}", "", f"Status `{p['status']}` / `{p['status_basis']}`; headline: {p['headline']}",
                  "", "```json", json.dumps({"interpretation": p["interpretation"], "guard_notes": p["guard_notes"],
                                             "evidence": [x for x in p["evidence"] if x["direction"]],
                                             "assumptions": [x for x in p["assumptions"] if x["check"] not in ("not_evaluated",)],
                                             "reviews": [c for c in p["catalysts"] if c["review"]]}, indent=1), "```", ""]
        print(f"{case['id']}: {'PASS' if ok_all else 'FAIL'}  " + "; ".join(r[0] for r in res if not r[1]))
    lines.insert(4, f"**{passed}/{total} cases pass all automatic checks.**\n")
    suffix = f"-{'-'.join(sorted(only))}" if only else ""
    out = ROOT / "evals/results" / f"{date.today().isoformat()}{suffix}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines))
    print(f"{passed}/{total} pass; wrote {out}")


if __name__ == "__main__":
    sys.exit(main())
