# Architecture

```mermaid
flowchart LR
    Documents --> Extractor --> Elements
    Portfolio --> Ingestion
    Universe --> Ingestion
    Ingestion --> Snapshot
    Snapshot --> Observations
    Elements --> Observations
    Observations --> Interpretation --> Validator
    Observations --> Briefing
    Validator --> Briefing
    Baseline --> Briefing --> Dashboard
```

The positions loader validates unique tickers, sides, dates, positive weights and share counts. The universe supplies sector comparators and company aliases. Market ingestion requests completed USD bars and corporate actions. News ingestion resolves relevance against aliases, filters undated items and deduplicates articles. Both feeds retain source and retrieval details.

The pipeline joins the book, universe and effective thesis by ticker. A captured snapshot can replace both live adapters for replay. Observations compute absolute, signed and sector-relative returns, evaluate available thresholds, and attach stable references. The model receives one position at a time. Schema and citation validation precede deterministic status gates and ranking. Every holding survives feed and model failures.

The dashboard reads briefing JSON and the editable thesis CSV. Source documents remain outside the static payload. Draft edits remain in the browser until export. In live mode, the workflow verifies the served briefing before recording dated snapshots for future comparisons. The hosted simulation uses fixed inputs and a separate deployment project.
