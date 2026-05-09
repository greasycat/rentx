from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from rentx.common.models import Listing
from rentx.search.store import upsert_parquet


def _mk(lid: str, addr: str, when: datetime) -> Listing:
    return Listing(
        listing_id=lid,
        source="zillow",
        address=addr,
        url=f"https://example.com/{lid}",
        scraped_at=when,
    )


def test_upsert_creates_then_merges(tmp_path: Path) -> None:
    out = tmp_path / "listings.parquet"
    t0 = datetime(2026, 5, 1, tzinfo=timezone.utc)
    t1 = t0 + timedelta(days=1)

    upsert_parquet([_mk("a", "1 First St", t0), _mk("b", "2 Second St", t0)], out)
    df = pd.read_parquet(out)
    assert len(df) == 2

    upsert_parquet([_mk("a", "1 First Street", t1), _mk("c", "3 Third St", t1)], out)
    df = pd.read_parquet(out)
    assert len(df) == 3
    a_row = df[df["listing_id"] == "a"].iloc[0]
    assert a_row["address"] == "1 First Street"


def test_upsert_empty_input_against_existing(tmp_path: Path) -> None:
    out = tmp_path / "listings.parquet"
    t0 = datetime(2026, 5, 1, tzinfo=timezone.utc)
    upsert_parquet([_mk("a", "1 A St", t0)], out)
    rows = upsert_parquet([], out)
    assert rows == 1
    df = pd.read_parquet(out)
    assert len(df) == 1


def test_upsert_empty_input_no_existing(tmp_path: Path) -> None:
    out = tmp_path / "listings.parquet"
    rows = upsert_parquet([], out)
    assert rows == 0
    assert out.exists()


def test_upsert_empty_input_with_empty_existing(tmp_path: Path) -> None:
    """Reproduces the KeyError: scraped_at bug after a blocked first run."""
    out = tmp_path / "listings.parquet"
    upsert_parquet([], out)  # first call writes empty
    rows = upsert_parquet([], out)  # second call must not KeyError
    assert rows == 0


def test_upsert_recovers_after_empty_existing(tmp_path: Path) -> None:
    out = tmp_path / "listings.parquet"
    upsert_parquet([], out)  # leftover empty file from a blocked run
    t0 = datetime(2026, 5, 1, tzinfo=timezone.utc)
    rows = upsert_parquet([_mk("a", "1 A St", t0)], out)
    assert rows == 1
    df = pd.read_parquet(out)
    assert df.iloc[0]["listing_id"] == "a"
