# Data Model & Storage

Shared schemas and storage layout used across all stages. Single source of truth — stage docs reference fields by name.

## Pydantic models

```python
from datetime import datetime
from pydantic import BaseModel, Field, HttpUrl

SCHEMA_VERSION = "1"

class Unit(BaseModel):
    bed: int | None
    bath: float | None
    sqft: int | None
    price: int | None  # USD/month
    available_from: datetime | None
    unit_label: str | None  # e.g. "A2", "Unit 305"

class Agent(BaseModel):
    agent_id: str  # sha1(name + email_or_phone)
    name: str | None
    email: str | None
    phone: str | None
    agency: str | None
    contact_form_url: HttpUrl | None

class Review(BaseModel):
    review_id: str  # sha1(listing_id + lower(text)[:200])
    listing_id: str
    source: str  # zillow, gmaps, apartmentratings
    text: str
    rating: int | None  # 1..5
    date: datetime | None
    author_handle: str | None
    sentiment_score: float | None  # -1..1
    review_topics: list[str] = []

class Listing(BaseModel):
    listing_id: str  # sha1(source + canonical_url)
    source: str
    name: str | None
    address: str
    lat: float | None
    lng: float | None
    url: HttpUrl
    units: list[Unit] = []
    amenities: list[str] = []
    photo_count: int | None
    pet_policy: str | None
    parking: str | None
    utilities_included: list[str] = []
    agent: Agent | None
    agent_email_status: str = "none"  # direct | form_only | none
    # Stage-2 enrichment
    review_count: int | None
    avg_rating: float | None
    sentiment_mean: float | None
    top_topics: list[str] = []
    # Lifecycle
    status: str = "active"  # active | stale | error
    schema_version: str = SCHEMA_VERSION
    scraped_at: datetime
    enriched_at: datetime | None

class OutreachEvent(BaseModel):
    listing_id: str
    agent_id: str
    event: str  # drafted | sent | reply | followup_sent | bounced | closed
    ts: datetime
    payload_json: dict  # template name, classification, etc.

class RunMetadata(BaseModel):
    run_id: str  # ULID
    stage: str  # search | review | report | email
    started_at: datetime
    finished_at: datetime | None
    config_snapshot: dict
    input_paths: list[str]
    input_hashes: dict[str, str]  # path -> sha256
    output_paths: list[str]
    git_sha: str | None
    counts: dict[str, int]
```

## Identity rules
- `listing_id = sha1(source + ":" + canonical_url)` — stable across re-runs.
- `agent_id = sha1(lower(name or "") + ":" + (email or phone or ""))` — collisions OK; ties broken by agency.
- `review_id = sha1(listing_id + ":" + lower(text)[:200])` — text-based dedupe across sources.
- `run_id` = ULID for sortability.

## Storage layout

```
data/
  raw/
    zillow/<YYYY-MM-DD>/page_<n>.{html,json}
    gmaps/<YYYY-MM-DD>/<query>.json
  processed/
    listings_raw.parquet
    listings_enriched.parquet
    reviews.parquet
    shortlist.csv
  state/
    outreach.sqlite
    dry_run/<run_id>/<listing_id>.eml
  reports/
    <run_id>/{report.html, map.html, run_metadata.json}
  logs/
    <run_id>.jsonl
```

## Storage choices

| store | what | why |
|---|---|---|
| Parquet | listings, reviews | columnar, fast Pandas IO, immutable per-run |
| SQLite | outreach state | mutable, transactional, easy joins |
| JSON Lines | logs, metadata | append-only, grep-friendly |
| Raw HTML/JSON | scraper artifacts | replay scrapers without re-fetching |

## Idempotency

Each stage upserts by primary key:
- `listings_*.parquet`: write to `tmp.parquet`, then merge by `listing_id` (latest `scraped_at` wins).
- `reviews.parquet`: union new with existing, drop duplicates by `review_id`.
- `outreach.sqlite`: `INSERT OR REPLACE` keyed on `(listing_id, event, ts)`.

## Schema versioning

- `SCHEMA_VERSION` constant in `common/models.py`.
- Bump on breaking changes; older Parquet readable via migration script in `scripts/migrate_v{N}_to_v{N+1}.py`.
- Do not change field semantics without bumping.

## Vocabularies

- `common/amenities.py`: canonical amenity list (`air_conditioning`, `in_unit_laundry`, `dishwasher`, `pet_friendly`, ...) plus alias map for source-specific synonyms.
- `common/topics.py`: review topic keyword groups.
