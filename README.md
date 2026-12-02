# Thesis Drift

Reckoning Machines research software for the portfolio manager's morning review. The dashboard ranks holdings by what changed, how the evidence bears on the written thesis, and which question deserves investigation.

**[Open the dashboard](https://rm-thesis-drift.pages.dev)** · [Analytical specification](docs/ANALYTICAL_SPEC.md) · [Architecture](docs/ARCHITECTURE.md) · [Agent coordination](docs/COORDINATION.md)

The hosted edition replays a dated simulation. Union Pacific terminal productivity, Hyatt management-fee economics and Waste Connections route density provide three independent research questions. Holdings, weights, prices, target values, news items and catalyst dates in the replay are hypothetical. Open a holding to inspect the observations, evidence, assumptions and next question. The Theses tab supports local drafts and CSV export.

## Run locally

From a checkout with Python 3.12 or later:

```sh
python -m venv .venv
. .venv/bin/activate
pip install -e '.[test]'
python -m pytest
python -m thesis_drift.pipeline --snapshot docs/contracts/fixtures/market_snapshot.example.json --briefing-date 2026-11-12 --no-llm
python -m http.server 8000 --directory build/site
```

Open http://localhost:8000. The offline command computes the observations, ranking and threshold checks. For model interpretation, set `OPENAI_API_KEY` and omit `--no-llm`. To fetch current market and news inputs, omit both `--snapshot` and `--briefing-date`. The live-data path uses an explicit trading calendar with a bounded date range.

## Evaluate and publish

Run `python -m evals.run` with a model key for the seven interpretation scenarios. Unit and integration tests run offline. Only the contents of `build/site/` belong on the static host. The daily workflow supports a separately configured live installation. Its repository variable `ENABLE_LIVE_PUBLICATION` must equal `true` to run. Configure the deployment project, site URL and credentials in that installation before enabling it.
