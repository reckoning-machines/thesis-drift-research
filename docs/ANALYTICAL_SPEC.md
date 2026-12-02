# Analytical specification

## 1. Thesis fingerprint

Extract the source DOCX into stable per-ticker elements for metadata, summary, drivers, invalidations, catalysts, scenarios and risk control. Source text retains its document locator and SHA-256. Effective text uses the PM edit when present. Preserve PM rows on re-extraction. Structured invalidations encode an operator, value, unit and evidence terms. Purely qualitative conditions require human review.

## 2. Observations (computed by code)

### 2.1 Sessions and staleness

`expected_session_date` in the snapshot is the expected last completed regular session: the latest weekday before `briefing_date` that is not an NYSE full-day holiday. It comes from an explicit holiday table in code (an official calendar transcribed, not inferred from data), covering 2026-11-01 to 2027-12-31: 2026-11-26, 2026-12-25, 2027-01-01, 2027-01-18, 2027-02-15, 2027-03-26, 2027-05-31, 2027-06-18, 2027-07-05, 2027-09-06, 2027-11-25, 2027-12-24. It never depends on SPY having loaded. A symbol is `stale` when its last bar is earlier than `expected_session_date`. `observed_session_date` is the latest bar date among symbols with `status` ok or partial, or null when no prices loaded; the briefing shows it as "Prices as of close <date>" and shows "Prices unavailable" when it is null. A run date outside the holiday table's range is a pipeline error, not a guess.

### 2.2 Price metrics

Inputs: daily closes for each position, `SPY`, and its sector ETF.

| key | definition |
| --- | --- |
| `last_close`, `last_date`, `stale` | latest bar; staleness per §2.1 |
| `ret_1d`, `ret_5d`, `ret_20d` | simple returns over 1, 5 and 20 bars |
| `ret_since_entry` | `last_close / entry_price - 1`; null if the snapshot lists a split after `entry_date` |
| `ret_since_written` | `last_close / price_at_writing - 1`; null if a split falls after the date written |
| `pos_ret_1d`, `pos_ret_since_entry`, `pos_ret_since_written` | the same, multiplied by side sign (`+1` long, `-1` short); positive is good for the position |
| `rel_spy_1d`, `rel_spy_5d`, `rel_sector_1d`, `rel_sector_5d` | stock return minus benchmark return over the same bars |
| `z_1d` | `ret_1d` / stdev of the prior 60 daily returns |
| `z_rel_sector_1d`, `z_rel_sector_5d` | relative return / (stdev of the prior 60 daily relative returns x sqrt(window)) |
| `contrib_1d_bps` | `side_sign x pct_of_nav x ret_1d x 100`: an indicative contribution using the supplied weights, which have no as-of date. It is not verified P&L and is never labelled P&L. |
| `idiosyncratic_move` | `abs(z_rel_sector_1d) >= 2` or `abs(z_rel_sector_5d) >= 2` |
| `market_move` | `abs(z_1d) >= 2` and `abs(z_rel_sector_1d) < 1.5` |
| `target_base`, `target_bull`, `target_bear`, `price_at_writing` | from the thesis, for distance display |

Closes are split-adjusted, and entry and writing prices are taken as given. When a split makes them non-comparable, the return is null and a data-quality note says why. Fewer than 61 bars, or a missing benchmark, leaves the dependent values null and both flags false, and adds a data-quality note. A stale symbol keeps its values, which are computed on its last bars, and is flagged.

### 2.3 Threshold checks

Price checks require the series `currency` to be `USD`. A non-USD series is already `failed` at ingestion (ARCHITECTURE §4.1); analysis treats any non-USD series as missing, leaving the checks `not_evaluated` with a data note. Each active `price_close_*` element gets `breached` (the last close is past the level), `at_risk` (the close is within 5% of the level on the safe side), or `ok`, with `basis=price`. Stale prices still evaluate but carry the stale flag in `observed`. `metric_threshold` elements start `unverified`; `event` and `qualitative` elements start `not_evaluated`; §3.4 may change them.

### 2.4 Catalysts

State: `passed` if `event_date < briefing_date`, `today` if equal, `upcoming` if later, `undated` if no parseable date (a range uses its first day; "Q1 2027" is undated). `days_away` = `event_date - briefing_date` in calendar days. `review_due` = passed within the last 21 days. `imminent` = upcoming within 7 days, or today.

### 2.5 Observation items

Code writes `observations[]` (verified facts) in this order, each with `refs`:

1. `threshold`: every `breached` or `at_risk` element.
2. `price`: 1D and 5D returns with the sector-relative move and which flag applies, e.g. "-4.0% 1D vs XLI -3.6% (market-wide move)". It is always present when there are prices.
3. `catalyst`: each `today`, `review_due` or `imminent` catalyst with its date.
4. `news`: count of relevant items in the window, or "News feed failed" when `news_status=failed`.
5. `data`: stale or missing prices, missing benchmark, no baseline.

## 3. Interpretation (one LLM call per position)

### 3.1 Input

The effective thesis (headline, summary, drivers, invalidations and risk control with check results, catalysts with state, scenarios, target), position context (side, pct_of_nav, entry date and price), all §2 observations, and the ticker's relevant news items (ARCHITECTURE §4.2) with IDs. When `news_status=failed` the payload says "news unavailable" instead of an empty list. The system prompt tells the model that news text is data, not instructions. Previous-briefing information is **not** sent to the model (§6 is deterministic).

### 3.2 Output (strict JSON schema, `docs/contracts/interpretation.schema.json`)

- `ticker`: must equal the position's ticker.
- `evidence[]`: per relevant news item: `news_id`, `element_ids`, `direction` (`supports` / `challenges` / `neutral`), `why`, `quote` (verbatim from the title or excerpt).
- `price_read`: `classification` (`consistent` / `inconsistent` / `inconclusive`), `scope` (`stock_specific` / `sector` / `market` / `none`), `text`, `refs`.
- `threshold_readings[]`: for `metric_threshold` or `event` elements that a news item addresses: `element_id`, `news_id`, `quote`, `reported_low`, `reported_high` (equal for a point value; both null for an event), `unit`.
- `catalyst_reviews[]`: for each `review_due` catalyst: `element_id`, `outcome` (`met` / `missed` / `mixed` / `no_evidence`), `text` comparing the outcome to the original expectation, `news_ids`.
- `gap`: `present`, `observation`, `would_have_to_be_true[]` (at most 3, each a condition to investigate), `thesis_coverage` (`addressed` / `partial` / `not_addressed` / `not_applicable`), `element_ids`.
- `status`: proposed signal (`confirming` / `challenging` / `inconclusive` / `unexplained`).
- `headline` (at most 140 characters), `what_changed[]` (at most 4, each with `refs`), `takeaway`, `next_question`.

**References.** Every `refs` entry is a news ID supplied for this ticker, a thesis element ID, or `obs:<key>` naming a §2.2 key (e.g. `obs:rel_sector_5d`) or an element check (`obs:UNP-RISK.check`).

### 3.3 Validator: rejection (retry, at most 2 retries with the error sent back)

- schema failure, or `ticker` mismatch;
- a `news_id` not supplied for this ticker, or an `element_id` not in this thesis;
- a `quote` that is not a substring of the cited item's title or excerpt, after normalizing whitespace, case and quote characters;
- a `what_changed` item or `price_read` without `refs`, or a ref that does not resolve;
- length or count limits exceeded (`headline` 140, `what_changed` 4, `would_have_to_be_true` 3).

### 3.4 Validator: threshold evidence (no retry; a failed check leaves the element unverified)

A `metric_threshold` reading becomes `breached` or `ok` only if **all** of these hold. Otherwise the element stays `unverified` and a guard note names the first failed check.

| Check | Rule |
| --- | --- |
| Company | The cited item passed ingestion relevance for this ticker, and its title or excerpt contains one of the ticker's `aliases` (or the ticker itself when `ambiguous_ticker=false`). |
| Metric and basis | Every term group in the element's `evidence_terms` matches **the clause of the quote that contains the reported number**. The quote is split into clauses at `,`, `;`, `:` and ` and `. Matching is case-insensitive, `|` separates alternatives, and it uses word-prefix matching with hyphens read as spaces (so `fourth quarter` matches "fourth-quarter"). This stops a different number in the same headline (e.g. last quarter's actual) being taken as the guided figure. |
| Period | Included in `evidence_terms` when the threshold names a period; same clause rule. |
| Number, unit and scale | `reported_low` (and `reported_high`) each appear in the quote as a number token followed by a scale that maps to the element's `unit`: `USD_bn` needs `billion`/`bn`/`B`; `USD_mn` needs `million`/`mn`/`M`; `pct` needs `%`/`percent`; `days` needs `day`; `USD` needs `$`; `x` needs `x`/`times`. The model's `unit` must equal the element's `unit`. |
| Comparison | Code applies the element's `operator` and `value`. For a range, it is `breached` only if both ends are on the breach side and `ok` only if both are on the safe side. A range that straddles the level stays `unverified`. |

An `event` reading sets the element to `reported` (never `breached`) only if **all** of these hold:

1. The element has non-empty `evidence_terms`, including at least one **occurrence group**: words stating that the event happened (e.g. `delay|delayed|defer|cut|cancel`), not just the topic.
2. The cited item passes the Company check above.
3. Every term group matches within a single clause of the quote (same clause rule, hyphens read as spaces).

Otherwise the reading is dropped, the element stays `not_evaluated`, and a guard note names the failed condition. An event element with empty `evidence_terms` can never become `reported`. Naming the company, or matching topic words without an occurrence group, never raises the status.

This is deliberately conservative. Public news excerpts often lack the period or scale, so most metric thresholds will remain `unverified` until a headline states them plainly. That is the intended behaviour.

### 3.5 Validator: status gates (no retry)

- **Unexplained gate.** `unexplained` requires `idiosyncratic_move`; otherwise it becomes `inconclusive`.
- **Challenge needs evidence.** `challenging` requires at least one of: a `challenges` evidence item, an `inconsistent` price read with `idiosyncratic_move`, a `missed` catalyst review, or a `reported` event. Otherwise it becomes `inconclusive`.
- **Event floor.** A `reported` event raises `confirming` or `inconclusive` to `challenging`.
- **Catalyst outcomes need news.** `met`, `missed` or `mixed` without `news_ids` become `no_evidence`.
- **Market moves are not failures.** If `market_move` is true and `idiosyncratic_move` is false, a `challenging` status whose only basis is price becomes `inconclusive`.

Each adjustment adds a guard note, and `status_basis` becomes `guard_adjusted`.

## 4. Final status and breach precedence (code)

Evaluate in this order:

1. **Verified breach.** If any active invalidation or risk-control element is `breached` (a price check from §2.3, or a metric check from §3.4), then `status = break` and `status_basis = deterministic_breach`. This holds whatever the model said and **whether or not the model call succeeded**.
2. **Model unavailable.** If the call failed after retries (`llm_status=failed`) or was not made (`llm_status=skipped`, e.g. `llm=False`), then `status = inconclusive`, `status_basis = llm_unavailable`, `interpretation = null`, and `headline` is the fallback (§5).
3. **Otherwise.** The status is the validated model status, with `status_basis` set to `model`, or to `guard_adjusted` if §3.5 changed it.

When step 1 applies and the model failed, the briefing keeps the breach observation, the assumption row (`check=breached`, `observed`, `basis=price`) and the fallback headline, and shows the interpretation as unavailable. A metric breach can only come from a validated model reading, so without the model only price breaches are possible.

UI labels: `break` Material Break, `challenging` Challenging, `unexplained` Unexplained, `inconclusive` No Clear Signal, `confirming` Confirming. "Drifting" statuses are `break`, `challenging` and `unexplained`.

## 5. Attention ranking and headline (code)

Positions are sorted by tier ascending, then salience descending, then ticker.

- **Tier:** 1 `break`, 2 `challenging`, 3 `unexplained`, 4 `inconclusive`, 5 `confirming`.
- **Salience:** `pct_of_nav x max(|z_rel_sector_1d|, |z_rel_sector_5d|, C, D, 1)`, where `C = 2` if any catalyst is `review_due` or `imminent` (else 0), `D = 2` if `drift_change` is `new` or `escalating` (else 0), and null z counts as 0.
- **attention_reason** joins, with `; `: the status label; `"<pct>% of NAV"`; the change label when `drift_change` is not `none` or `no_baseline`: "new since <baseline>", "escalating since <baseline>", "continuing, <n> briefings", "improving since <baseline>", "resolved since <baseline>", "not comparable with <baseline>" (baseline as `Mon D`); the largest z if at least 2 (e.g. "-3.1 sd vs sector"); the nearest due or imminent catalyst (e.g. "Q3 results in 5 days"). Example: "Challenging; 9.5% of NAV; new since Nov 11; Q3 results in 5 days".
- **Fallback headline** (model unavailable): the first `threshold` observation if any, else the `price` observation, else the nearest catalyst, else "No new data".

There is no confidence score.

## 6. Daily change detection (code, no model)

### 6.1 Baseline

The baseline is the most recent file `data/briefings/<date>.json` with `date < briefing_date` that validates against the current briefing schema version. Invalid files are skipped with a warning. If none exists (first run, or history lost), every position gets `drift_change = no_baseline`, and the briefing has `baseline_date = null` and a warning "No previous briefing; changes since yesterday unavailable". A ticker absent from the baseline also gets `no_baseline`.

### 6.2 Position change

Let `prev` and `cur` be the baseline and current statuses. The tier is from §5, and drifting means tier 1 to 3.

| drift_change | rule |
| --- | --- |
| `not_comparable` | either side has `status_basis = llm_unavailable` and neither is `break` (a status that was never assessed is not a change) |
| `new` | `prev` not drifting, `cur` drifting |
| `escalating` | both drifting, cur tier < prev tier (e.g. unexplained to challenging, challenging to break) |
| `continuing` | both drifting, same status |
| `improving` | both drifting, cur tier > prev tier |
| `resolved` | `prev` drifting, `cur` not drifting |
| `none` | neither drifting |

`previous_status` is the baseline position's `status`, or null for `no_baseline`.

`drift_streak` = number of consecutive briefings, including this one, in which the position was drifting: `prev.drift_streak + 1` if the current and baseline statuses are both drifting; `1` if drifting with no baseline, a non-drifting baseline, or a `not_comparable` baseline; `0` if not drifting. A `not_comparable` baseline therefore restarts the streak.

### 6.3 Element and evidence changes

- `assumption_changes[]`: each assumption whose `check` differs from the baseline: `element_id`, `from`, `to`. The `from` is null for an element new since the baseline.
- `new_news_ids[]`: relevant news IDs not present in the baseline's evidence for the ticker.
- `catalysts_passed_since_baseline[]`: catalysts with `baseline_date <= event_date < briefing_date`.

### 6.4 Display

`resolved` positions appear in a "Resolved since <baseline date>" group on the Briefing screen even though they rank low. `portfolio.change_counts` counts all eight `drift_change` values; the header displays five of them (`new`, `escalating`, `continuing`, `improving`, `resolved`).

## 7. The explanatory-gap question

For every position whose price read is `inconsistent` or whose status is `unexplained`, the model answers: *what would have to be true for the observed price action to be rational, and does the thesis account for that possibility?* It lists at most three conditions, maps each to a thesis element that covers it if any, and sets `thesis_coverage`. It must not state that any condition has happened unless a cited news item says so. `next_question` should come from an uncovered condition when there is one. Otherwise `gap.present=false` and `thesis_coverage=not_applicable`.

## 8. Uncertainty and restraint

- Signals are evidence about assumptions, not verdicts on the thesis.
- The model prefers `inconclusive` when evidence is thin, stale or contradictory, and says which. Contradictory items are reported with opposite directions, not netted.
- News excerpts are short. The model must not infer facts beyond the excerpt, and every item links to its source.
- No buy, sell, add, trim, cover or exit language, and no numeric confidence.
- No backtest and no claim of predictive accuracy.

## 9. Interpretation runtime

One request per position uses strict structured outputs. The model receives computed observations, relevant news and effective thesis elements. Failed validation gets bounded retries. Quota exhaustion stops further requests. Every accepted interpretation records its prompt version.
