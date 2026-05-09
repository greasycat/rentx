# 02 — Review Stage

## Goal
Enrich each listing from stage 1 with detail-page data (full unit list, agent contact, amenities) and aggregated reviews. Output a clean, scoreable dataset.

## Inputs
- `data/processed/listings_raw.parquet`
- Optional: list of `listing_id`s to re-process (for incremental runs).

## Outputs
- `data/processed/listings_enriched.parquet` — one row per `listing_id`, superset of raw.
- `data/processed/reviews.parquet` — one row per review, joined to `listing_id`.

## Per-listing detail crawl

Visit `listing.url` and extract:
- Full unit table: bed, bath, sqft, price, availability date.
- Amenities (normalize via vocabulary in `common/amenities.py`).
- Pet, parking, utilities-included flags.
- Photos count (proxy for listing quality).
- Agent block: name, phone, email (often hidden behind a contact form — see below).
- Contact form URL or `mailto:` href.

If email is gated behind a form, mark `agent_email_status = "form_only"` and store the form URL. Stage 4 handles form submission separately if enabled.

## Review collection

Source order (highest priority first):
1. **Zillow reviews** — on the same detail page when present.
2. **Google Maps reviews** — match by `(name, lat, lng)` within 50m radius.
3. **ApartmentRatings.com** — match by name + city; lower trust.

Per review capture:
- `text`, `rating` (1–5), `date`, `author_handle?`, `source`.

## Cleaning

- Dedupe across sources: `sha1(lower(text)[:200] + listing_id)` as `review_id`.
- Language: keep English only for MVP (`langdetect`).
- Spam filter: drop reviews under 20 chars, or with >40% character repetition.
- Date parsing: handle relative ("3 months ago") via `dateparser`.

## Sentiment

- **MVP**: VADER (`vaderSentiment`) — fast, no GPU, decent on consumer text.
- **Stretch**: HuggingFace `distilbert-base-uncased-finetuned-sst-2-english` — better accuracy, slower, optional CUDA.
- Pick at config time: `review.sentiment_model = "vader" | "distilbert"`.
- Store both `sentiment_score` (-1..1 normalized) and the raw model output for debugging.

## Topic tags (lightweight)

- Keyword/regex match per topic: `noise`, `maintenance`, `roaches`, `parking`, `staff`, `value`.
- Output `review_topics: list[str]` per review.
- Avoid full topic modeling for MVP (small N per listing, noisy results).

## Tasks
1. Detail page scraper per source (start with Zillow).
2. Review scraper per source (Zillow, Google, ApartmentRatings).
3. Source matcher: link Google reviews to Zillow listings via geo + name.
4. Review normalizer + dedupe.
5. Sentiment scorer (VADER first).
6. Topic tagger (regex dictionary).
7. Aggregate per-listing: `review_count, avg_rating, sentiment_mean, top_topics`.
8. Write Parquet outputs; idempotent upsert by `listing_id` / `review_id`.
9. CLI: `rentx review --in listings_raw.parquet --out listings_enriched.parquet`.

## Schema additions on `Listing`
- `unit_count`, `photo_count`, `pet_policy`, `parking`, `utilities_included`
- `agent_email_status` (`direct` | `form_only` | `none`)
- `review_count`, `avg_rating`, `sentiment_mean`, `top_topics`

## Edge cases
- Listing exists but has zero reviews → keep, set review fields to null.
- Detail page 404 → mark `status=stale`, skip review crawl.
- Google Maps geo-match ambiguous (multiple POIs near same point) → require name fuzzy ≥ 0.8.
- Review pagination: Zillow loads more on scroll; Google requires clicking "More reviews".

## Verification
- `rentx review --limit 20` on a small Parquet.
- Inspect: `review_count > 0` for at least 50% of listings; `avg_rating` between 1 and 5.
- Manually compare 3 listings' aggregate against the live page.
