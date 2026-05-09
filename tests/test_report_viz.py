from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from rentx.common.models import Listing, Unit
from rentx.report.viz import build_viz


def _mk_listing(
    lid: str,
    name: str,
    address: str,
    lat: float | None = 32.2,
    lng: float | None = -110.9,
    units: list[Unit] | None = None,
    review_count: int | None = None,
    avg_rating: float | None = None,
    sentiment_mean: float | None = None,
    top_topics: list[str] | None = None,
    source: str = "zillow",
) -> Listing:
    return Listing(
        listing_id=lid,
        source=source,
        name=name,
        address=address,
        lat=lat,
        lng=lng,
        url=f"https://example.com/{lid}",
        units=units or [],
        review_count=review_count,
        avg_rating=avg_rating,
        sentiment_mean=sentiment_mean,
        top_topics=top_topics or [],
        scraped_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        enriched_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
    )


def _write_parquet(rows: list[Listing], path: Path) -> None:
    pd.DataFrame([r.flat_row() for r in rows]).to_parquet(path, index=False)


def _embedded_data(html: str) -> list[dict]:
    m = re.search(r"const LISTINGS = (\[.*?\]);", html, re.DOTALL)
    assert m, "LISTINGS literal not found"
    return json.loads(m.group(1))


def test_build_viz_emits_markers(tmp_path: Path) -> None:
    parquet = tmp_path / "in.parquet"
    out = tmp_path / "viz.html"
    photos = tmp_path / "photos"
    photos.mkdir()
    _write_parquet(
        [
            _mk_listing(
                "lid_aaa1234567890abcdef",
                "Sunset Villas",
                "456 Sunset Blvd",
                units=[Unit(bed=1, bath=1, price=1200), Unit(bed=2, bath=2, price=1800)],
                review_count=5,
                avg_rating=4.0,
                sentiment_mean=0.3,
                top_topics=["staff", "value"],
            ),
            _mk_listing("lid_bbb2", "Other", "1 Second St"),
        ],
        parquet,
    )

    n = build_viz(parquet, out, photos)
    assert n == 2
    html = out.read_text()
    data = _embedded_data(html)
    by_name = {d["name"]: d for d in data}
    sv = by_name["Sunset Villas"]
    assert sv["min_price"] == 1200
    assert sv["max_price"] == 1800
    assert sv["min_bed"] == 1
    assert sv["max_bed"] == 2
    assert sv["unit_count"] == 2
    assert sv["review_count"] == 5
    assert sv["top_topics"] == ["staff", "value"]
    assert sv["photo_name"] is None  # photos dir empty


def test_build_viz_skips_missing_geo(tmp_path: Path) -> None:
    parquet = tmp_path / "in.parquet"
    out = tmp_path / "viz.html"
    _write_parquet(
        [
            _mk_listing("lid_a1", "with geo", "addr"),
            _mk_listing("lid_b2", "no geo", "addr2", lat=None, lng=None),
        ],
        parquet,
    )
    n = build_viz(parquet, out, tmp_path / "nope")
    assert n == 1
    data = _embedded_data(out.read_text())
    assert [d["name"] for d in data] == ["with geo"]


def test_build_viz_emits_source(tmp_path: Path) -> None:
    parquet = tmp_path / "in.parquet"
    out = tmp_path / "viz.html"
    _write_parquet(
        [
            _mk_listing("z1", "Z House", "1 Z St", source="zillow"),
            _mk_listing("a1", "A House", "1 A St", source="apartmentscom"),
        ],
        parquet,
    )
    build_viz(parquet, out, tmp_path / "photos")
    data = _embedded_data(out.read_text())
    by_name = {d["name"]: d for d in data}
    assert by_name["Z House"]["source"] == "zillow"
    assert by_name["A House"]["source"] == "apartmentscom"


def test_build_viz_finds_first_photo(tmp_path: Path) -> None:
    parquet = tmp_path / "in.parquet"
    out = tmp_path / "out" / "viz.html"
    photos = tmp_path / "photos"

    lid = "abc1234567890def_long_suffix"
    prefix = lid[:16]
    pdir = photos / prefix
    pdir.mkdir(parents=True)
    (pdir / "photo_001.jpg").write_bytes(b"x")
    (pdir / "photo_002.jpg").write_bytes(b"x")

    _write_parquet([_mk_listing(lid, "P", "addr")], parquet)
    build_viz(parquet, out, photos)
    data = _embedded_data(out.read_text())
    assert data[0]["photo_name"] == "photo_001.jpg"
    assert data[0]["id_prefix"] == prefix