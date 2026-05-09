from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from rentx.common.models import Listing, Review
from rentx.review.store import upsert_listings, upsert_reviews


def _mk_listing(lid: str, scraped: datetime, enriched: datetime | None = None) -> Listing:
    return Listing(
        listing_id=lid,
        source="zillow",
        address=f"{lid} test st",
        url=f"https://example.com/{lid}",
        scraped_at=scraped,
        enriched_at=enriched,
    )


def _mk_review(rid: str, lid: str = "L1") -> Review:
    return Review(review_id=rid, listing_id=lid, source="zillow", text="x" * 30)


def test_upsert_listings_round_trip(tmp_path: Path) -> None:
    p = tmp_path / "listings.parquet"
    a = _mk_listing("L1", datetime(2026, 1, 1, tzinfo=timezone.utc))
    b = _mk_listing("L2", datetime(2026, 1, 1, tzinfo=timezone.utc))
    n = upsert_listings([a, b], p)
    assert n == 2
    assert len(pd.read_parquet(p)) == 2


def test_upsert_listings_prefers_enriched(tmp_path: Path) -> None:
    p = tmp_path / "listings.parquet"
    base_ts = datetime(2026, 1, 1, tzinfo=timezone.utc)
    raw = _mk_listing("L1", base_ts)
    upsert_listings([raw], p)
    enriched = _mk_listing("L1", base_ts, enriched=base_ts)
    n = upsert_listings([enriched], p)
    assert n == 1
    df = pd.read_parquet(p)
    assert df.iloc[0]["enriched_at"] is not None


def test_upsert_reviews_dedupe(tmp_path: Path) -> None:
    p = tmp_path / "reviews.parquet"
    upsert_reviews([_mk_review("r1"), _mk_review("r2")], p)
    n = upsert_reviews([_mk_review("r2"), _mk_review("r3")], p)
    assert n == 3
    df = pd.read_parquet(p)
    assert set(df["review_id"]) == {"r1", "r2", "r3"}


def test_upsert_empty_no_crash(tmp_path: Path) -> None:
    p = tmp_path / "listings.parquet"
    assert upsert_listings([], p) == 0
    assert p.exists()
