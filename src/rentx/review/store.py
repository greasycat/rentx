from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

import pandas as pd

from rentx.common.models import Listing, Review


def _listings_to_frame(listings: Iterable[Listing]) -> pd.DataFrame:
    rows = [ll.flat_row() for ll in listings]
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows)


def _reviews_to_frame(reviews: Iterable[Review]) -> pd.DataFrame:
    rows = [r.model_dump(mode="json") for r in reviews]
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows)


def upsert_listings(listings: Iterable[Listing], path: Path) -> int:
    """Latest scraped_at wins per listing_id. Mirrors search.store semantics."""
    new_df = _listings_to_frame(listings)
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = pd.read_parquet(path) if path.exists() else pd.DataFrame()

    if new_df.empty and existing.empty:
        if not path.exists():
            new_df.to_parquet(path, index=False)
        return 0
    if new_df.empty:
        return len(existing)
    if existing.empty:
        merged = new_df
    else:
        merged = pd.concat([existing, new_df], ignore_index=True)
        merged["scraped_at"] = pd.to_datetime(
            merged["scraped_at"], utc=True, errors="coerce"
        )
        # Latest scrape wins; if tied, prefer the row with `enriched_at` set.
        if "enriched_at" in merged.columns:
            merged["enriched_at"] = pd.to_datetime(
                merged["enriched_at"], utc=True, errors="coerce"
            )
            merged["_enrich_rank"] = merged["enriched_at"].notna().astype(int)
            merged = (
                merged.sort_values(["scraped_at", "_enrich_rank"])
                .drop_duplicates(subset=["listing_id"], keep="last")
                .drop(columns=["_enrich_rank"])
                .reset_index(drop=True)
            )
        else:
            merged = (
                merged.sort_values("scraped_at")
                .drop_duplicates(subset=["listing_id"], keep="last")
                .reset_index(drop=True)
            )
    merged.to_parquet(path, index=False)
    return len(merged)


def upsert_reviews(reviews: Iterable[Review], path: Path) -> int:
    """Idempotent on review_id; latest write wins."""
    new_df = _reviews_to_frame(reviews)
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = pd.read_parquet(path) if path.exists() else pd.DataFrame()

    if new_df.empty and existing.empty:
        if not path.exists():
            new_df.to_parquet(path, index=False)
        return 0
    if new_df.empty:
        return len(existing)
    merged = (
        new_df
        if existing.empty
        else pd.concat([existing, new_df], ignore_index=True)
    )
    merged = merged.drop_duplicates(subset=["review_id"], keep="last").reset_index(
        drop=True
    )
    merged.to_parquet(path, index=False)
    return len(merged)
