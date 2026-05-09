# 00 — Overview

## Goals
- Find rentals in a target market faster than manual browsing.
- Combine listing data with reviews to surface places worth contacting.
- Automate the first-touch email to agents while keeping a human in the loop.

## Non-goals
- Not a public-facing product. Single-user CLI / personal tool.
- No real-time alerts (MVP runs are batch).
- No paid scraping vendors required for MVP.

## Pipeline

```
[Search]   →   [Review]   →   [Report]   →   [Email]
   |              |              |              |
listings_raw   listings_      report.html   outreach.sqlite
.parquet       enriched.       map.html
               parquet         shortlist.csv
               reviews.parquet
```

Each stage reads its predecessor's artifact from `data/processed/` and writes its own. Stages are independently runnable for re-runs and debugging.

## Repo layout

```
rentx/
  src/rentx/
    common/        # config, logging, models, storage, http
    search/        # stage 1: scrape listing index
    review/        # stage 2: detail + reviews enrichment
    report/        # stage 3: scoring, viz, html
    email/         # stage 4: outreach, templates, tracking
    cli.py         # entrypoint per stage + full pipeline
  data/
    raw/<source>/<YYYY-MM-DD>/
    processed/
  docs/plans/      # this directory
  notebooks/       # ad-hoc analysis
  tests/
  pyproject.toml
  Makefile
```

## Run modes

- Per-stage CLI: `rentx search --region tucson-az --price-max 1500`
- Full pipeline: `rentx run --region tucson-az` (chains all stages)
- Orchestrator (optional, post-MVP): Prefect or plain `make` targets.

## Configuration
- `.env` for secrets (Gmail OAuth, proxy URL).
- `config.yaml` for non-secret defaults (regions, weights, filters).
- Loaded via `pydantic-settings`.

## Common dependencies
- `playwright` — anti-bot heavy pages (Zillow detail, Google Maps).
- `scrapy` — light parsing where Playwright is overkill.
- `pydantic` + `pydantic-settings` — models, config.
- `httpx` — REST calls (Places API if used).
- `pandas` + `pyarrow` — Parquet IO + analysis.
- `plotly` + `jinja2` — visualization + HTML reports.
- `tenacity` — retry / backoff.
- `sqlite-utils` — outreach state.
- `python-dotenv` — env loading.

## Cross-cutting concerns
- **Data model**: see `data-model.md`.
- **Anti-bot**: see `anti-bot-bypass.md`.
- **Logging**: structured JSON via `structlog`; per-run log file under `data/logs/`.
- **Idempotency**: each stage keyed by deterministic IDs (see `data-model.md`); re-runs upsert.

## Stage docs
- [01 — Search stage](01-search-stage.md)
- [02 — Review stage](02-review-stage.md)
- [03 — Report synthesis](03-report-synthesis.md)
- [04 — Email automation](04-email-automation.md)
- [Data model](data-model.md)
- [Anti-bot bypass](anti-bot-bypass.md)
