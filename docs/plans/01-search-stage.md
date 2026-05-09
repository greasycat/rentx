# 01 — Search Stage

## Goal
Build a deduplicated index of candidate rental listings for a target region, applying coarse pre-filters at query time so downstream stages process less garbage.

## Inputs
- Region identifier (e.g. `tucson-az`) or bbox (`west, south, east, north`).
- Pre-filters: `price_max`, `price_min`, `beds_min`, required amenities (e.g. `air_conditioning`), `pets_allowed`.
- Optional: region IDs from prior runs (Zillow `regionId`).

## Outputs
- `data/processed/listings_raw.parquet` — one row per `listing_id`.
- `data/raw/<source>/<date>/page_<n>.html` (or JSON) — kept for replay/debugging.

## Sources

### Zillow (primary)
- URL is fully driven by `searchQueryState` JSON encoded into the query string (see README example).
- Pre-filter via `filterState.mp.max` (price), `filterState.ac.value` (a/c), `pets`, etc.
- Pagination via `pagination.currentPage`. Detect last page when result list becomes empty.
- Use Playwright (anti-bot heavy). Parse list cards from rendered DOM or intercept the JSON XHR Zillow loads (`/async-create-search-page-state`).

### Google Maps (secondary)
- Two options:
  1. **Places API** (preferred if quota allows) — clean JSON, requires API key, rate limits.
  2. **Scraped search** — Playwright on `google.com/maps/search/?q=...`, parse result panel.
- Use to cross-reference Zillow hits and find listings Zillow missed (independent agencies).

### Apartments.com (later)
- Out of MVP scope. Stub the source class so it can be added without changing orchestration.

## Architecture

```python
class SearchSource(Protocol):
    name: str
    def search(self, query: SearchQuery) -> Iterable[Listing]: ...

class ZillowSource(SearchSource): ...
class GMapsSource(SearchSource): ...
```

Orchestrator iterates sources, merges results by canonical key, writes Parquet.

## Tasks
1. `SearchQuery` dataclass + URL builder for Zillow `searchQueryState`.
2. Playwright session w/ stealth + persistent context (see `anti-bot-bypass.md`).
3. Page enumerator: walk pagination until empty/repeat.
4. List-card parser → `Listing` model.
5. Google Maps source (Places API path first; scrape fallback).
6. Dedupe across sources by `(normalized_address, unit_id_or_null)`.
7. Persist Parquet keyed by `listing_id`.
8. Tenacity-wrapped retries; circuit breaker per source.
9. CLI: `rentx search --region tucson-az --price-max 1500 --out data/processed/listings_raw.parquet`.

## Fields collected
| field | type | notes |
|---|---|---|
| `listing_id` | str | sha1(source + canonical_url) |
| `source` | str | `zillow`, `gmaps`, ... |
| `name` | str | building / listing name |
| `address` | str | normalized via `usaddress` |
| `lat`, `lng` | float | from source if present, else geocode later |
| `agent_name` | str? | often only on detail page; may be null here |
| `agent_email` | str? | rarely available pre-detail-crawl |
| `units` | list[Unit] | bed/bath/sqft/price; from list card if present |
| `amenities` | list[str] | normalized vocabulary |
| `url` | str | canonical detail URL |
| `scraped_at` | datetime | UTC |

See `data-model.md` for the full Pydantic schema.

## Edge cases
- Map-bounded queries return different results than region-id queries — run both and merge.
- Lazy-loaded cards: scroll the result panel until count stabilizes.
- "Featured" duplicates: same listing appears on multiple pages — dedupe by canonical URL.
- Stale cards: card present but detail URL 404s — mark `status=stale`, skip in stage 2.
- Per-listing unit count varies (multi-family buildings can have 20+ units).

## Verification
- Run `rentx search --region tucson-az --price-max 1500 --limit 50`.
- Inspect `listings_raw.parquet`: count > 0, no duplicate `listing_id`, `address` non-empty.
- Spot-check 5 random rows against the live site.
