# 03 — Report Synthesis & Visualization

## Goal
Turn enriched listings into a ranked shortlist plus visual artifacts that let the user quickly identify which places to contact.

## Inputs
- `data/processed/listings_enriched.parquet`
- `data/processed/reviews.parquet`
- `config.yaml` → `report.weights`, `report.amenity_must_have`, `report.commute_origin`

## Outputs
- `data/processed/shortlist.csv` — top-N listings with score + reason.
- `data/reports/<run_id>/report.html` — single-page summary.
- `data/reports/<run_id>/map.html` — interactive Plotly map.
- `data/reports/<run_id>/run_metadata.json` — inputs, weights, code version.

## Scoring

Configurable weighted sum, normalized to 0–100.

| component | default weight | source |
|---|---|---|
| price fit (closer to user target = higher) | 0.30 | min unit price vs `price_target` |
| amenity match (count of must-haves present) | 0.20 | `amenities` ∩ `must_have` |
| sentiment | 0.20 | `sentiment_mean` |
| review volume (capped log) | 0.10 | `log1p(review_count)`, capped at log(50) |
| avg rating | 0.10 | `avg_rating / 5` |
| commute | 0.10 | great-circle distance to `commute_origin` (later: real routing) |

Weights live in config so users can re-rank without re-running scrapers.

## Visualizations

- **Map**: Plotly Mapbox, marker per listing, color = score, hover = name + price + rating.
- **Price vs rating scatter**: spot value outliers.
- **Amenity heatmap**: listings × amenities, presence matrix.
- **Review topic bars** (top 10 listings only): topic frequency.
- **Score breakdown** (top 10): stacked bar of score components.

All figures are Plotly so they embed in the HTML report and stay interactive.

## HTML report

- Jinja2 template (`src/rentx/report/templates/report.html.j2`).
- Sections: run summary, shortlist table, map, charts, per-listing cards (top 20).
- Per-listing card: photo (first), key stats, top 3 review excerpts, "Send inquiry" link to mailto / contact form.

## Tasks
1. Scoring module (`scoring.py`) — pure functions, takes DataFrame + weights.
2. Plotly figure builders (`figures.py`).
3. Jinja2 template + render driver (`render.py`).
4. CSV/JSON export (`export.py`).
5. `run_metadata.json` writer (snapshots weights, input file hashes, git sha).
6. CLI: `rentx report --in listings_enriched.parquet --out data/reports/`.
7. **Stretch**: Streamlit dashboard for live weight tuning.

## Edge cases
- Listings with null `sentiment_mean` (no reviews) → use neutral 0 with a flag, surfaced in the report.
- Commute origin not configured → drop component, redistribute weight.
- All listings score ≤ 30 → warn that filters were too tight.

## Reproducibility
Every report writes `run_metadata.json` containing:
- input parquet file paths + sha256
- config snapshot (weights, filters)
- git commit
- timestamp
- N listings in / out

## Verification
- `rentx report --in <small parquet>` produces HTML and CSV.
- Open `report.html` in browser; confirm map renders, top-N table populated.
- Re-run with same inputs + config → identical scores (deterministic).
