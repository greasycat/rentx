from __future__ import annotations

import asyncio
from collections import Counter
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

from rentx.common.config import Settings
from rentx.common.logging_setup import log
from rentx.common.models import Listing, Review
from rentx.review import normalize, topics
from rentx.review.sentiment import build_scorer
from rentx.review.sources.apartmentscom import ApartmentscomDetailSource
from rentx.review.sources.gmaps import GMapsReviewSource
from rentx.review.sources.zillow import ZillowDetailSource
from rentx.review.store import upsert_listings, upsert_reviews


def _coerce_nan_to_none(rec: dict[str, Any]) -> dict[str, Any]:
    """Pandas reads missing numeric cells as NaN. Pydantic v2 rejects NaN for
    ``int | None`` / ``float | None`` fields, so coerce before validate."""
    import math

    out: dict[str, Any] = {}
    for k, v in rec.items():
        if isinstance(v, float) and math.isnan(v):
            out[k] = None
        else:
            out[k] = v
    return out


def _listings_from_parquet(path: Path) -> list[Listing]:
    df = pd.read_parquet(path)
    return [
        Listing.model_validate(_coerce_nan_to_none(row))
        for row in df.to_dict(orient="records")
    ]


def _already_enriched_ids(path: Path) -> set[str]:
    """Listing IDs in ``path`` whose ``enriched_at`` is non-null."""
    if not path.exists():
        return set()
    import pyarrow.parquet as pq

    schema_names = set(pq.read_schema(path).names)
    if "listing_id" not in schema_names or "enriched_at" not in schema_names:
        return set()
    df = pd.read_parquet(path, columns=["listing_id", "enriched_at"])
    done = df[df["enriched_at"].notna()]
    return set(done["listing_id"].astype(str).tolist())


def _aggregate_per_listing(
    listing: Listing, reviews: list[Review]
) -> Listing:
    """Compute review-derived fields on the listing.

    ``review_count`` and ``avg_rating`` may already be set by the source-
    specific parser from authoritative metadata (apartments.com's JSON-LD
    ``aggregateRating``). Per-review ratings aren't always populated on
    apartments.com, so we preserve the source aggregate when the per-review
    ratings list is empty. ``sentiment_mean`` and ``top_topics`` are always
    computed from the (filtered) review set.
    """
    if not reviews:
        return listing.model_copy(
            update={
                # Don't clobber a non-zero review_count from source metadata
                # just because zero reviews survived language/length filters.
                "review_count": listing.review_count if listing.review_count else 0,
                "avg_rating": listing.avg_rating,
                "sentiment_mean": None,
                "top_topics": [],
            }
        )
    ratings = [r.rating for r in reviews if isinstance(r.rating, int)]
    sentiments = [
        r.sentiment_score for r in reviews if isinstance(r.sentiment_score, (int, float))
    ]
    topic_counter: Counter[str] = Counter()
    for r in reviews:
        topic_counter.update(r.review_topics)

    review_count = listing.review_count if listing.review_count else len(reviews)
    # Prefer the listing's pre-set avg_rating (from authoritative source
    # metadata like apartments.com's aggregateRating, which averages over
    # all reviews — not just the first 5 a sub-source returned). Compute
    # from per-review ratings only as a fallback.
    avg_rating: float | None = listing.avg_rating
    if avg_rating is None and ratings:
        avg_rating = sum(ratings) / len(ratings)

    return listing.model_copy(
        update={
            "review_count": review_count,
            "avg_rating": avg_rating,
            "sentiment_mean": (
                sum(sentiments) / len(sentiments) if sentiments else None
            ),
            "top_topics": [t for t, _ in topic_counter.most_common(3)],
        }
    )


def _enrich_reviews(
    reviews: Iterable[Review], sentiment_model: str
) -> list[Review]:
    """Filter, dedupe, sentiment-score, topic-tag. Pure CPU, no I/O."""
    valid = [r for r in reviews if normalize.is_valid(r.text)]
    deduped = normalize.dedupe(valid)
    if not deduped:
        return []
    scorer = build_scorer(sentiment_model)
    out: list[Review] = []
    for r in deduped:
        out.append(
            r.model_copy(
                update={
                    "sentiment_score": scorer.score(r.text),
                    "review_topics": topics.tag(r.text),
                }
            )
        )
    return out


async def run_review(
    settings: Settings,
    in_path: Path,
    out_listings: Path,
    out_reviews: Path,
    limit: int | None = None,
    sentiment_model: str = "vader",
    listing_ids: list[str] | None = None,
    save_photos: bool = True,
    photos_max: int = 10,
    force: bool = False,
    checkpoint_every: int = 10,
    gmaps: bool = False,
) -> tuple[int, int]:
    """Drive the review stage end-to-end.

    Returns (enriched_listings_total, reviews_total) after upsert.
    """
    settings.ensure_dirs()
    listings = _listings_from_parquet(in_path)
    if listing_ids:
        wanted = set(listing_ids)
        listings = [ll for ll in listings if ll.listing_id in wanted]
    if not listings:
        log.warning("review.no_listings", in_path=str(in_path))
        return 0, 0

    skipped = 0
    if not force and not listing_ids:
        # Skip listings already enriched in the output parquet (fully done).
        # Listings with cached HTML on disk but no parquet entry still flow
        # through; ``ZillowDetailSource`` will parse them from cache instead
        # of doing a live fetch. ``--only`` overrides skip.
        done_parquet = _already_enriched_ids(out_listings)
        if done_parquet:
            before = len(listings)
            listings = [ll for ll in listings if ll.listing_id not in done_parquet]
            skipped = before - len(listings)

    log.info(
        "review.start",
        listings=len(listings),
        skipped=skipped,
        limit=limit,
        sentiment=sentiment_model,
        force=force,
    )
    if not listings:
        log.info("review.nothing_to_do", reason="all_already_enriched")
        # Still report what's in the output parquet.
        existing = pd.read_parquet(out_listings) if out_listings.exists() else pd.DataFrame()
        existing_reviews = pd.read_parquet(out_reviews) if out_reviews.exists() else pd.DataFrame()
        return len(existing), len(existing_reviews)

    by_source: dict[str, list[Listing]] = {}
    for ll in listings:
        by_source.setdefault(ll.source, []).append(ll)

    gmaps_source: GMapsReviewSource | None = None
    if gmaps:
        try:
            gmaps_source = GMapsReviewSource(settings)
            log.info("review.gmaps_enabled")
        except RuntimeError as e:
            log.warning("review.gmaps_disabled", err=str(e))

    pending_listings: list[Listing] = []
    pending_reviews: list[Review] = []
    listings_total = 0
    reviews_total = 0

    def _flush(reason: str) -> None:
        nonlocal listings_total, reviews_total
        if not pending_listings and not pending_reviews:
            return
        listings_total = upsert_listings(pending_listings, out_listings)
        reviews_total = upsert_reviews(pending_reviews, out_reviews)
        log.info(
            "review.checkpoint",
            reason=reason,
            wrote_listings=len(pending_listings),
            wrote_reviews=len(pending_reviews),
            listings_total=listings_total,
            reviews_total=reviews_total,
        )
        pending_listings.clear()
        pending_reviews.clear()

    for src_name, src_listings in by_source.items():
        if src_name == "zillow":
            src: Any = ZillowDetailSource(settings)
        elif src_name == "apartmentscom":
            src = ApartmentscomDetailSource(settings)
        else:
            log.info("review.source_skipped", source=src_name, count=len(src_listings))
            pending_listings.extend(src_listings)
            continue

        async for enriched_one, raw_revs in src.iter_enrich(
            src_listings,
            limit=limit,
            save_photos=save_photos,
            photos_max=photos_max,
        ):
            combined_revs: list[Review] = list(raw_revs)
            if gmaps_source is not None:
                # Off the event loop — gmaps client is sync HTTP/cache.
                gmaps_listing, gmaps_revs = await asyncio.to_thread(
                    gmaps_source._enrich_one, enriched_one, 0, 0
                )
                enriched_one = gmaps_listing
                combined_revs.extend(gmaps_revs)

            cooked = _enrich_reviews(combined_revs, sentiment_model)
            aggregated = _aggregate_per_listing(enriched_one, cooked)
            pending_listings.append(aggregated)
            pending_reviews.extend(cooked)
            if len(pending_listings) >= checkpoint_every:
                _flush("interval")

    _flush("final")
    log.info(
        "review.write",
        listings_path=str(out_listings),
        reviews_path=str(out_reviews),
        listings_total=listings_total,
        reviews_total=reviews_total,
    )
    return listings_total, reviews_total
