"""Validator for model interpretations (ANALYTICAL_SPEC §3.3 to §3.5).

reject_errors(): problems that trigger a retry (bad citations, quotes, refs, limits).
apply(): threshold evidence matching and status gates; never retries; records guard notes.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..theses.elements import Thesis
from .observations import Observations

HEADLINE_MAX = 140
WHAT_CHANGED_MAX = 4
WHTBT_MAX = 3
OPS = {"<": lambda a, b: a < b, "<=": lambda a, b: a <= b, ">": lambda a, b: a > b, ">=": lambda a, b: a >= b}

_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-",
                         " ": " "})


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").translate(_QUOTES)).strip().lower()


def tokens(text: str) -> list[str]:
    t = norm(text).replace("-", " ")
    return [w.rstrip(".") for w in re.findall(r"[a-z0-9$][a-z0-9&/.+$]*", t)]


def term_matches(term: str, toks: list[str]) -> bool:
    words = tokens(term)
    if not words:
        return False
    n = len(words)
    for i in range(len(toks) - n + 1):
        if all(toks[i + j].startswith(words[j]) for j in range(n)):
            return True
    return False


def groups_match(evidence_terms: str, text: str) -> tuple[bool, str | None]:
    toks = tokens(text)
    for g in [g.strip() for g in evidence_terms.split(";") if g.strip()]:
        if not any(term_matches(alt, toks) for alt in g.split("|") if alt.strip()):
            return False, g
    return True, None


def clauses(quote: str) -> list[str]:
    q = norm(quote)
    parts = re.split(r",\s|;\s?|:\s| and ", q)
    return [p for p in parts if p.strip()]


_NUM = re.compile(r"(\$)?\s?(\d[\d,]*(?:\.\d+)?)\s*(%|percent|billion|bn|b|million|mn|m|days?|x|times)?(?![a-z])")
SCALES = {"USD_bn": {"billion", "bn", "b"}, "USD_mn": {"million", "mn", "m"}, "pct": {"%", "percent"},
          "days": {"day", "days"}, "x": {"x", "times"}}


_RANGE_JOIN = re.compile(r"^\s*(?:to|-|and)\s*\$?\s*$")


def numbers_with_scale(clause: str) -> list[tuple[float, str | None, bool]]:
    """Numbers with their scale word. In a range like "850 to 950 million" or "$22.5-$26.5 billion" the
    first number inherits the scale (and dollar sign) of the second."""
    ms = list(_NUM.finditer(clause))
    out = []
    for i, m in enumerate(ms):
        try:
            v = float(m.group(2).replace(",", ""))
        except ValueError:
            continue
        scale, dollar = m.group(3), bool(m.group(1))
        if scale is None and i + 1 < len(ms) and _RANGE_JOIN.match(clause[m.end():ms[i + 1].start()]):
            scale = ms[i + 1].group(3)
            dollar = dollar or bool(ms[i + 1].group(1))
        out.append((v, scale, dollar))
    return out


def number_in_clause(value: float, unit: str, clause: str) -> bool:
    for v, scale, dollar in numbers_with_scale(clause):
        if abs(v - value) > 1e-9:
            continue
        if unit in SCALES:
            if scale in SCALES[unit]:
                return True
        elif unit == "USD":
            if dollar and scale is None:
                return True
        else:  # count and anything unscaled
            return True
    return False


def company_ok(item: dict, uni_row) -> bool:
    text = f"{item.get('title', '')} {item.get('excerpt', '')}"
    low = norm(text)
    for a in uni_row.aliases:
        if re.search(rf"(?<![a-z0-9]){re.escape(a.lower())}(?![a-z0-9])", low):
            return True
    t = uni_row.ticker
    if re.search(rf"(\$|\((nasdaq|nyse):\s?){re.escape(t)}\b", text, re.I):
        return True
    if not uni_row.ambiguous_ticker and re.search(rf"\b{re.escape(t)}\b", text):
        return True
    return False


@dataclass
class Context:
    ticker: str
    thesis: Thesis
    uni_row: object
    news: dict[str, dict]          # id -> snapshot news item for this ticker
    obs: Observations
    review_due: set[str] = field(default_factory=set)

    def ref_ok(self, ref: str) -> bool:
        if ref in self.news or ref in self.thesis.ids:
            return True
        if ref.startswith("obs:"):
            return ref[4:] in self.obs.values
        return False


def _in_item(quote: str, item: dict) -> bool:
    q = norm(quote)
    return bool(q) and (q in norm(item.get("title", "")) or q in norm(item.get("excerpt", "")))


def reject_errors(raw: dict, ctx: Context) -> list[str]:
    e = []
    if raw.get("ticker") != ctx.ticker:
        e.append(f"ticker must be {ctx.ticker}")
    ids = ctx.thesis.ids
    for ev in raw["evidence"]:
        if ev["news_id"] not in ctx.news:
            e.append(f"evidence cites unknown news_id {ev['news_id']} (use only the IDs supplied for {ctx.ticker})")
            continue
        if not _in_item(ev["quote"], ctx.news[ev["news_id"]]):
            e.append(f"evidence quote for {ev['news_id']} is not verbatim from its title or excerpt: {ev['quote'][:80]!r}")
        for x in ev["element_ids"]:
            if x not in ids:
                e.append(f"unknown element_id {x}")
    for tr in raw["threshold_readings"]:
        if tr["element_id"] not in ids:
            e.append(f"threshold reading for unknown element_id {tr['element_id']}")
        if tr["news_id"] not in ctx.news:
            e.append(f"threshold reading cites unknown news_id {tr['news_id']}")
        elif not _in_item(tr["quote"], ctx.news[tr["news_id"]]):
            e.append(f"threshold reading quote for {tr['news_id']} is not verbatim from its title or excerpt")
    for cr in raw["catalyst_reviews"]:
        if cr["element_id"] not in ids:
            e.append(f"catalyst review for unknown element_id {cr['element_id']}")
        for n in cr["news_ids"]:
            if n not in ctx.news:
                e.append(f"catalyst review cites unknown news_id {n}")
    for x in raw["gap"]["element_ids"]:
        if x not in ids:
            e.append(f"gap cites unknown element_id {x}")
    for i, w in enumerate(raw["what_changed"]):
        if not w["refs"]:
            e.append(f"what_changed[{i}] has no refs")
        for r in w["refs"]:
            if not ctx.ref_ok(r):
                e.append(f"what_changed[{i}] ref {r!r} does not resolve (use news IDs, element IDs or obs:<key> from the input)")
    pr = raw["price_read"]
    if not pr["refs"]:
        e.append("price_read has no refs")
    for r in pr["refs"]:
        if not ctx.ref_ok(r):
            e.append(f"price_read ref {r!r} does not resolve")
    if len(raw["headline"]) > HEADLINE_MAX:
        e.append(f"headline longer than {HEADLINE_MAX} characters")
    if len(raw["what_changed"]) > WHAT_CHANGED_MAX:
        e.append(f"at most {WHAT_CHANGED_MAX} what_changed items")
    if len(raw["gap"]["would_have_to_be_true"]) > WHTBT_MAX:
        e.append(f"at most {WHTBT_MAX} would_have_to_be_true conditions")
    return e


def _metric_reading(tr: dict, el: dict, item: dict, ctx: Context) -> tuple[str, str]:
    """Return (check, note) for a metric_threshold reading per §3.4."""
    if not company_ok(item, ctx.uni_row):
        return "unverified", "company"
    if tr["reported_low"] is None:
        return "unverified", "number"
    if (tr["unit"] or "") != el["unit"]:
        return "unverified", "unit"
    low = float(tr["reported_low"])
    high = float(tr["reported_high"]) if tr["reported_high"] is not None else low
    clause = next((c for c in clauses(tr["quote"]) if number_in_clause(low, el["unit"], c)), None)
    if clause is None:
        has_num = any(abs(v - low) < 1e-9 for c in clauses(tr["quote"]) for v, _, _ in numbers_with_scale(c))
        return "unverified", ("scale" if has_num else "number")
    if high != low and not number_in_clause(high, el["unit"], clause):
        return "unverified", "number"
    ok, failed = groups_match(el["evidence_terms"], clause)
    if not ok:
        return "unverified", "metric" if failed == el["evidence_terms"].split(";")[0].strip() else f"terms ({failed})"
    op, thr = el["operator"], float(el["value"])
    b_low, b_high = OPS[op](low, thr), OPS[op](high, thr)
    if b_low and b_high:
        return "breached", ""
    if not b_low and not b_high:
        return "ok", ""
    return "unverified", "range straddles the threshold"


def _event_reading(tr: dict, el: dict, item: dict, ctx: Context) -> tuple[str, str]:
    terms = el["evidence_terms"]
    groups = [g for g in terms.split(";") if g.strip()]
    if len(groups) < 2:
        return "not_evaluated", "event has no topic and occurrence terms; never evaluated"
    if not company_ok(item, ctx.uni_row):
        return "not_evaluated", "company"
    for c in clauses(tr["quote"]):
        ok, _ = groups_match(terms, c)
        if ok:
            return "reported", ""
    _, failed = groups_match(terms, tr["quote"])
    return "not_evaluated", f"event terms not matched in one clause ({failed or 'clause'})"


RANK = {"breached": 3, "reported": 3, "ok": 2, "unverified": 1, "not_evaluated": 0}


def apply(raw: dict, ctx: Context) -> tuple[dict, dict[str, dict], list[str], str, bool]:
    """Returns (raw with adjusted catalyst reviews, updated checks, guard notes, status, adjusted?)."""
    notes: list[str] = []
    checks = {k: dict(v) for k, v in ctx.obs.checks.items()}

    for tr in raw["threshold_readings"]:
        el = ctx.thesis.by_id(tr["element_id"])
        item = ctx.news.get(tr["news_id"])
        if el is None or item is None or el["element_id"] not in checks:
            continue
        ck = el["check_kind"]
        if ck == "metric_threshold":
            state, why = _metric_reading(tr, el, item, ctx)
        elif ck == "event":
            state, why = _event_reading(tr, el, item, ctx)
        else:
            continue
        if why:
            notes.append(f"{el['element_id']}: reading from {tr['news_id']} left {state} ({why} check failed)"
                         if why in ("company", "metric", "number", "unit", "scale") or why.startswith("terms")
                         else f"{el['element_id']}: reading from {tr['news_id']} left {state} ({why})")
        cur = checks[el["element_id"]]
        if RANK.get(state, 0) > RANK.get(cur["check"], 0) and state in ("breached", "ok", "reported"):
            cur.update(check=state, basis="news_reported", refs=[tr["news_id"]],
                       observed=f"quote: '{tr['quote'][:160]}'")

    for cr in raw["catalyst_reviews"]:
        if cr["outcome"] in ("met", "missed", "mixed") and not cr["news_ids"]:
            notes.append(f"{cr['element_id']}: catalyst outcome '{cr['outcome']}' changed to 'no_evidence' (no news cited)")
            cr["outcome"] = "no_evidence"
    raw["catalyst_reviews"] = [cr for cr in raw["catalyst_reviews"] if cr["element_id"] in ctx.review_due]

    status = raw["status"]
    original = status
    idio = ctx.obs.idiosyncratic
    challenges = any(ev["direction"] == "challenges" for ev in raw["evidence"])
    missed = any(cr["outcome"] == "missed" for cr in raw["catalyst_reviews"])
    reported = any(c["check"] == "reported" for c in checks.values())
    price_incons = raw["price_read"]["classification"] == "inconsistent" and idio

    if status == "unexplained" and not idio:
        status = "inconclusive"
        notes.append("Status 'unexplained' changed to 'inconclusive': no stock-specific move (idiosyncratic_move is false)")
    if status == "challenging" and ctx.obs.market_move and not idio and not (challenges or missed or reported):
        status = "inconclusive"
        notes.append("Status 'challenging' changed to 'inconclusive': the move matches the market or sector and there is no other evidence")
    if status == "challenging" and not (challenges or price_incons or missed or reported):
        status = "inconclusive"
        notes.append("Status 'challenging' changed to 'inconclusive': no challenging evidence, missed catalyst, "
                     "reported event or stock-specific inconsistent price read")
    if reported and status in ("confirming", "inconclusive"):
        status = "challenging"
        ev = [k for k, c in checks.items() if c["check"] == "reported"]
        notes.append(f"Status raised to 'challenging': invalidation event reported ({', '.join(ev)})")
    return raw, checks, notes, status, status != original
