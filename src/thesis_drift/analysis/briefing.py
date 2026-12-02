"""Assemble, rank and validate the morning briefing (ANALYTICAL_SPEC §3 to §6, contracts/briefing.schema.json)."""
from __future__ import annotations

import json
import re
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path

import jsonschema

from ..theses.elements import Thesis, effective_text, is_edited
from . import changes, prompts, validator
from . import llm as llm_mod
from .observations import Observations, compute

log = logging.getLogger("thesis_drift.briefing")
CONTRACTS = Path(__file__).resolve().parents[3] / "docs/contracts"
TIER = changes.TIER
LABEL = {"break": "Material Break", "challenging": "Challenging", "unexplained": "Unexplained",
         "inconclusive": "No Clear Signal", "confirming": "Confirming"}


def _schema(name: str) -> dict:
    return json.loads((CONTRACTS / f"{name}.schema.json").read_text())


INTERP_SCHEMA = llm_mod.strip_for_openai(_schema("interpretation"))


def _text_el(r: dict) -> dict:
    return {"element_id": r["element_id"], "label": r["label"] or None, "text": effective_text(r),
            "edited": is_edited(r), "origin": r["origin"]}


def thesis_block(t: Thesis) -> dict:
    scen = [{"case": r["label"], "price": float(r["value"]) if r["value"] else None, "text": effective_text(r)}
            for r in t.of("scenario")]
    head = t.one("headline")
    pt = t.one("price_target")
    return {"headline": _text_el(head), "summary": [_text_el(r) for r in t.of("summary")],
            "drivers": [_text_el(r) for r in t.of("driver")], "scenarios": scen,
            "price_target": _text_el(pt) if pt else _text_el(head),
            "horizon": (t.meta("horizon") or {}).get("source_text"),
            "date_written": (t.meta("date_written") or {}).get("event_date") or None,
            "source_file": head["source_file"],
            "pm_edit_count": sum(1 for r in t.rows if is_edited(r) or r["origin"] == "pm")}


def interpret(position: dict, thesis: Thesis, obs: Observations, ctx: validator.Context, news_items, news_status,
              briefing_date: str, client) -> dict:
    user = prompts.payload(position, thesis, obs, news_items, news_status, briefing_date)
    return llm_mod.call_json(client, prompts.SYSTEM, user, INTERP_SCHEMA, "position_interpretation",
                         check=lambda d: validator.reject_errors(d, ctx))


_ID_REF = re.compile(r"\b[A-Z.]{1,6}-[0-9a-f]{10}\b|\bobs:[\w.\-]+")


def clean_headline(text: str) -> str:
    """Remove citation IDs the model sometimes copies into the headline (refs belong in refs fields)."""
    out = _ID_REF.sub("", text)
    out = re.sub(r"\(\s*[;,\s]*\)", "", out)
    return re.sub(r"\s{2,}", " ", out).strip(" ;,")


def fallback_headline(items: list[dict]) -> str:
    for kind in ("threshold", "price", "catalyst"):
        for it in items:
            if it["kind"] == kind:
                return it["text"][:140]
    return "No new data"


def _assess_position(position, thesis, universe, snapshot, briefing_date, client) -> dict:
    t = position["ticker"]
    obs = compute(position, thesis, snapshot, universe, briefing_date)
    feed = snapshot["news"].get(t) or {"status": "failed", "items": [], "retrieved_at": None}
    news_items = feed.get("items", [])
    ctx = validator.Context(ticker=t, thesis=thesis, uni_row=universe[t], news={n["id"]: n for n in news_items},
                            obs=obs, review_due={c["element_id"] for c in obs.catalysts if c["review_due"]})
    raw, llm_status, notes, quota = None, "skipped", [], False
    checks, proposed, adjusted = obs.checks, None, False
    if client is not None:
        try:
            raw = interpret(position, thesis, obs, ctx, news_items, feed["status"], str(briefing_date), client)
            llm_status = "ok"
        except llm_mod.QuotaExhausted:
            llm_status = "failed"
            quota = True
        except Exception as e:
            llm_status = "failed"
            log.warning("%s: model unavailable: %s", t, str(e)[:300])
    if raw is not None:
        raw, checks, notes, proposed, adjusted = validator.apply(raw, ctx)

    breached = [k for k, c in checks.items() if c["check"] == "breached"]
    if breached:
        status, basis = "break", "deterministic_breach"
    elif raw is None:
        status, basis = "inconclusive", "llm_unavailable"
    else:
        status, basis = proposed, ("guard_adjusted" if adjusted else "model")

    items = list(obs.items)
    for k, c in checks.items():
        if c["basis"] == "news_reported" and c["check"] in ("breached", "reported", "ok"):
            verb = {"breached": "breached", "reported": "reported as having occurred", "ok": "checked and not breached"}[c["check"]]
            items.insert(0 if c["check"] == "breached" else len(items),
                         {"kind": "threshold", "text": f"{k} {verb} per cited news ({c['observed']})",
                          "refs": [k] + c["refs"]})

    assessed = {}
    if raw:
        for ev in raw["evidence"]:
            assessed.setdefault(ev["news_id"], ev)
    evidence = []
    for n in news_items:
        a = assessed.get(n["id"])
        evidence.append({"news_id": n["id"], "title": n["title"], "publisher": n["publisher"], "url": n["url"],
                         "published_at": n["published_at"], "direction": a["direction"] if a else None,
                         "element_ids": a["element_ids"] if a else [], "why": a["why"] if a else None,
                         "quote": a["quote"] if a else None, "publisher_domain": n.get("publisher_domain"),
                         "url_kind": n.get("url_kind", "google_news_redirect"), "retrieved_at": n["retrieved_at"]})
    reviews = {cr["element_id"]: {"outcome": cr["outcome"], "text": cr["text"], "news_ids": cr["news_ids"]}
               for cr in (raw["catalyst_reviews"] if raw else [])}
    cats = []
    for c in obs.catalysts:
        c = dict(c)
        c["review"] = reviews.get(c["element_id"])
        cats.append(c)
    assumptions = []
    for r in thesis.thresholds:
        ck = checks[r["element_id"]]
        assumptions.append({"element_id": r["element_id"], "kind": r["kind"], "text": effective_text(r),
                            "edited": is_edited(r), "origin": r["origin"], "check_kind": ck["check_kind"],
                            "check": ck["check"], "observed": ck["observed"], "basis": ck["basis"],
                            "refs": ck["refs"]})
    interp = None
    if raw is not None:
        interp = {"what_changed": raw["what_changed"], "price_read": raw["price_read"], "gap": raw["gap"],
                  "takeaway": raw["takeaway"], "next_question": raw["next_question"]}
    dq = list(obs.data_quality)
    if llm_status == "failed":
        dq.append("Analysis unavailable: OpenAI credits exhausted" if quota
                  else "Analysis unavailable: model call failed after retries")
    # Contract: model headline when the model is available (prompt rule 11 requires it to name any breach);
    # otherwise the deterministic fallback, which leads with the breach observation.
    headline = clean_headline(raw["headline"]) if raw is not None else fallback_headline(items)
    u = universe[t]
    sp = snapshot["prices"].get(t) or {}
    return {
        "rank": 0, "ticker": t, "company": position["company"], "side": position["side"],
        "pct_of_nav": position["pct_of_nav"], "shares": position["shares"], "entry_date": position["entry_date"],
        "entry_price": position["entry_price"], "analyst": (thesis.meta("analyst") or {}).get("source_text"),
        "sector": (thesis.meta("sector") or {}).get("source_text"), "sector_etf": u.sector_etf,
        "status": status, "status_basis": basis, "attention_reason": "", "headline": headline[:140],
        "market": obs.market, "observations": items, "interpretation": interp, "assumptions": assumptions,
        "evidence": evidence, "catalysts": cats, "thesis": thesis_block(thesis),
        "news_status": feed["status"], "llm_status": llm_status, "guard_notes": notes, "data_quality": dq,
        "price_provenance": {"status": sp.get("status", "failed"), "provider": sp.get("provider", "yahoo_chart_v8"),
                             "source_url": sp.get("source_url", ""),
                             "retrieved_at": sp.get("retrieved_at") or snapshot["generated_at"],
                             "error": sp.get("error")},
        "news_retrieved_at": feed.get("retrieved_at"),
        "change": None,
        "_salience_z": max(abs((obs.market or {}).get("z_rel_sector_1d") or 0),
                           abs((obs.market or {}).get("z_rel_sector_5d") or 0)),
    }


def _mdy(d: str) -> str:
    x = date.fromisoformat(d)
    return f"{x.strftime('%b')} {x.day}"


def _rank_and_reason(positions: list[dict], baseline_date: str | None) -> None:
    for p in positions:
        cat_due = any(c["review_due"] or c["imminent"] for c in p["catalysts"])
        d = 2 if p["change"]["drift_change"] in ("new", "escalating") else 0
        p["_salience"] = p["pct_of_nav"] * max(p["_salience_z"], 2 if cat_due else 0, d, 1)
        parts = [LABEL[p["status"]], f"{p['pct_of_nav']:g}% of NAV"]
        ch = p["change"]["drift_change"]
        if baseline_date and ch not in ("none", "no_baseline"):
            b = _mdy(baseline_date)
            parts.append({"new": f"new since {b}", "escalating": f"escalating since {b}",
                          "continuing": f"continuing, {p['change']['drift_streak']} briefings",
                          "improving": f"improving since {b}", "resolved": f"resolved since {b}",
                          "not_comparable": f"not comparable with {b}"}[ch])
        m = p["market"] or {}
        zs = [(m.get("z_rel_sector_1d"), "1D"), (m.get("z_rel_sector_5d"), "5D")]
        zs = [(z, w) for z, w in zs if z is not None and abs(z) >= 2]
        if zs:
            z, w = max(zs, key=lambda x: abs(x[0]))
            parts.append(f"{z:+.1f} sd vs sector ({w})")
        due = [c for c in p["catalysts"] if c["review_due"] or c["imminent"]]
        if due:
            c = min(due, key=lambda c: abs(c["days_away"] or 0))
            when = ("today" if c["state"] == "today" else f"in {c['days_away']} days" if c["state"] == "upcoming"
                    else "review due")
            name = re.split(r"\s[(\[]|[,;]", c["event"])[0].strip()
            parts.append(f"{name[:48]} {when}")
        p["attention_reason"] = "; ".join(parts)
    positions.sort(key=lambda p: (TIER[p["status"]], -p["_salience"], p["ticker"]))
    for i, p in enumerate(positions, 1):
        p["rank"] = i
        del p["_salience"], p["_salience_z"]


def build_briefing(positions, theses, universe, snapshot, baseline, briefing_date, thesis_csv_sha256, *,
                   llm: bool = True, client=None) -> dict:
    bd = briefing_date if isinstance(briefing_date, date) else date.fromisoformat(str(briefing_date))
    warnings: list[str] = []
    if llm and client is None:
        try:
            client = llm_mod.make_client()
        except Exception as e:
            warnings.append(f"Model unavailable for all positions: {str(e)[:120]}")
            client = None
    if not llm:
        client = None
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(_assess_position, p, theses[p["ticker"]], universe, snapshot, bd.isoformat(), client)
                for p in positions]
        out = [f.result() for f in futs]
    bdate = baseline["briefing_date"] if baseline else None
    if baseline is None:
        warnings.append("No previous briefing; changes since yesterday unavailable")
    for p in out:
        p["_briefing_date"] = bd.isoformat()
        p["change"] = changes.diff(p, baseline)
        del p["_briefing_date"]
    _rank_and_reason(out, bdate)

    failed_llm = [p["ticker"] for p in out if p["llm_status"] == "failed"]
    if failed_llm:
        warnings.append(f"Model unavailable for {', '.join(failed_llm)}")
    if llm_mod.QUOTA_EXHAUSTED.is_set():
        warnings.append("OpenAI credits exhausted during this run; remaining positions were not sent to the model")
    bench_fail = sorted({s for s in ["SPY"] + [universe[p["ticker"]].sector_etf for p in out]
                         if (snapshot["prices"].get(s) or {}).get("status", "failed") == "failed"})
    if bench_fail:
        warnings.append(f"Benchmark price data failed: {', '.join(bench_fail)}")
    nf = [p["ticker"] for p in out if p["news_status"] == "failed"]
    pf = [p["ticker"] for p in out if p["market"] is None]
    if len(nf) > 3:
        warnings.append(f"News failed for {len(nf)} positions")
    if len(pf) > 3:
        warnings.append(f"Prices failed for {len(pf)} positions")

    counts = {k: 0 for k in TIER}
    ch = {k: 0 for k in ["new", "escalating", "continuing", "improving", "resolved", "none", "not_comparable",
                         "no_baseline"]}
    for p in out:
        counts[p["status"]] += 1
        ch[p["change"]["drift_change"]] += 1
    with_ret = [p for p in out if p["market"] and p["market"]["contrib_1d_bps"] is not None]
    gross = sum(p["pct_of_nav"] for p in out) or 1
    spy = snapshot["prices"].get("SPY") or {}
    spy_bars = spy.get("bars") or []
    spy_ret = (spy_bars[-1]["close"] / spy_bars[-2]["close"] - 1) if spy.get("status") != "failed" and len(spy_bars) > 1 else None
    doc = {
        "schema_version": "1", "briefing_date": bd.isoformat(),
        "expected_session_date": snapshot["expected_session_date"],
        "observed_session_date": snapshot["observed_session_date"],
        "baseline_date": bdate, "thesis_csv_sha256": thesis_csv_sha256,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "model": llm_mod.model_name() if client is not None else None,
        "prompt_version": prompts.PROMPT_VERSION,
        "portfolio": {
            "position_count": len(out),
            "gross_long_pct": round(sum(p["pct_of_nav"] for p in out if p["side"] == "long"), 2),
            "gross_short_pct": round(sum(p["pct_of_nav"] for p in out if p["side"] == "short"), 2),
            "indicative_contrib_1d_bps": round(sum(p["market"]["contrib_1d_bps"] for p in with_ret), 1) if with_ret else None,
            "contrib_coverage_pct": round(100 * sum(p["pct_of_nav"] for p in with_ret) / gross, 1),
            "benchmark": "SPY", "benchmark_ret_1d": round(spy_ret, 6) if spy_ret is not None else None,
            "counts": counts, "change_counts": ch},
        "positions": out, "warnings": warnings,
    }
    jsonschema.validate(doc, _schema("briefing"), format_checker=jsonschema.FormatChecker())
    if client is not None:
        log.warning("LLM usage: %s", llm_mod.usage_summary())
    return doc
