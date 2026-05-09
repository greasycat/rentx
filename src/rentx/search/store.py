from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

import pandas as pd

from rentx.common.models import Listing


def _to_frame(listings: Iterable[Listing]) -> pd.DataFrame:
    rows = [ll.flat_row() for ll in listings]
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows)


def upsert_parquet(listings: Iterable[Listing], path: Path) -> int:
    """Write or merge listings into a Parquet file keyed by listing_id.

    Latest scraped_at wins on conflict. Returns total row count after write.
    Safe to call with zero new listings; existing file is preserved.
    """
    new_df = _to_frame(listings)
    path.parent.mkdir(parents=True, exist_ok=True)

    existing = (
        pd.read_parquet(path) if path.exists() else pd.DataFrame()
    )

    if new_df.empty and existing.empty:
        # Nothing to write; leave or create an empty marker file.
        if not path.exists():
            new_df.to_parquet(path, index=False)
        return 0
    if new_df.empty:
        return len(existing)
    if existing.empty:
        merged = new_df
    else:
        merged = pd.concat([existing, new_df], ignore_index=True)
        merged["scraped_at"] = pd.to_datetime(merged["scraped_at"], utc=True, errors="coerce")
        merged = (
            merged.sort_values("scraped_at")
            .drop_duplicates(subset=["listing_id"], keep="last")
            .reset_index(drop=True)
        )

    merged.to_parquet(path, index=False)
    return len(merged)
