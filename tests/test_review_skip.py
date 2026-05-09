from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from rentx.common.models import Listing
from rentx.review.orchestrator import _already_enriched_ids
from rentx.review.sources.zillow import _disk_html_index


def _listing(lid: str, enriched: datetime | None) -> Listing:
    return Listing(
        listing_id=lid,
        source="zillow",
        address=f"{lid} test st",
        url=f"https://example.com/{lid}",
        scraped_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        enriched_at=enriched,
    )


def test_already_enriched_returns_only_done_ids(tmp_path: Path) -> None:
    p = tmp_path / "enriched.parquet"
    rows = [
        _listing("L1", datetime(2026, 4, 1, tzinfo=timezone.utc)).flat_row(),
        _listing("L2", None).flat_row(),
        _listing("L3", datetime(2026, 4, 2, tzinfo=timezone.utc)).flat_row(),
    ]
    pd.DataFrame(rows).to_parquet(p, index=False)

    assert _already_enriched_ids(p) == {"L1", "L3"}


def test_already_enriched_empty_when_missing(tmp_path: Path) -> None:
    assert _already_enriched_ids(tmp_path / "nope.parquet") == set()


def test_already_enriched_handles_missing_column(tmp_path: Path) -> None:
    p = tmp_path / "no_enriched_col.parquet"
    pd.DataFrame([{"listing_id": "L1"}]).to_parquet(p, index=False)
    assert _already_enriched_ids(p) == set()


def test_disk_html_index_collects_paths(tmp_path: Path) -> None:
    # Mirror the on-disk layout used by ZillowDetailSource._save_page.
    run_dir = tmp_path / "zillow" / "detail" / "2026-05-07" / "20260507T000000Z"
    run_dir.mkdir(parents=True)
    (run_dir / "abc1234567890def.html").write_text("hi")
    (run_dir / "abc1234567890def.url.txt").write_text("u")
    (run_dir / "0011223344556677.html").write_text("hi")

    idx = _disk_html_index(tmp_path)
    assert set(idx.keys()) == {"abc1234567890def", "0011223344556677"}
    assert idx["abc1234567890def"].read_text() == "hi"


def test_disk_html_index_empty_when_root_missing(tmp_path: Path) -> None:
    assert _disk_html_index(tmp_path) == {}


def test_disk_html_index_picks_latest_when_duplicate(tmp_path: Path) -> None:
    import os
    import time

    a = tmp_path / "zillow" / "detail" / "2026-05-01" / "run1"
    b = tmp_path / "zillow" / "detail" / "2026-05-02" / "run2"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    p_old = a / "abc1234567890def.html"
    p_new = b / "abc1234567890def.html"
    p_old.write_text("old")
    time.sleep(0.01)
    p_new.write_text("new")
    # Force unambiguous ordering even on coarse mtime resolution.
    os.utime(p_old, (1_700_000_000, 1_700_000_000))
    os.utime(p_new, (1_700_001_000, 1_700_001_000))

    idx = _disk_html_index(tmp_path)
    assert idx["abc1234567890def"] == p_new
