from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

from rentx.common.models import Listing
from rentx.report.server import _BookmarkStore, create_app


def _listing(lid: str) -> dict:
    return Listing(
        listing_id=lid,
        source="zillow",
        name=f"Place {lid}",
        address=f"{lid} test st",
        lat=32.2,
        lng=-110.9,
        url=f"https://example.com/{lid}",
        scraped_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    ).flat_row()


@pytest.fixture
def app(tmp_path: Path):
    listings = tmp_path / "listings.parquet"
    pd.DataFrame([_listing(f"abcdef0123456789_listing_{i}") for i in range(3)]).to_parquet(
        listings, index=False
    )
    photos = tmp_path / "photos"
    photos.mkdir()
    bookmarks = tmp_path / "bookmarks.json"
    static_html = tmp_path / "viz.html"
    static_html.write_text("<html>placeholder</html>")
    return create_app(
        listings_path=listings,
        photos_dir=photos,
        multi_path=None,
        bookmarks_path=bookmarks,
        static_html_path=static_html,
    )


@pytest.fixture
def client(app):
    return app.test_client()


def test_index_serves_static_html(client) -> None:
    r = client.get("/")
    assert r.status_code == 200
    assert b"placeholder" in r.data


def test_api_listings_returns_three(client) -> None:
    r = client.get("/api/listings")
    assert r.status_code == 200
    data = r.get_json()
    assert "listings" in data
    assert len(data["listings"]) == 3
    assert "profiles" in data


def test_api_profiles_empty_without_multi(client) -> None:
    assert client.get("/api/profiles").get_json() == []


def test_bookmark_lifecycle(client) -> None:
    lid = "abcdef0123456789"  # matches the first listing's id_prefix
    assert client.get("/api/bookmarks").get_json() == []

    r = client.post(f"/api/bookmarks/{lid}")
    assert r.status_code == 200
    body = r.get_json()
    assert body["bookmarked"] is True
    assert body["added"] is True

    # Idempotent: second add reports added=False.
    body2 = client.post(f"/api/bookmarks/{lid}").get_json()
    assert body2["added"] is False
    assert body2["bookmarked"] is True

    assert client.get("/api/bookmarks").get_json() == [lid]

    r = client.delete(f"/api/bookmarks/{lid}")
    assert r.status_code == 200
    assert r.get_json()["bookmarked"] is False
    assert client.get("/api/bookmarks").get_json() == []


def test_bookmark_unknown_id_404(client) -> None:
    r = client.post("/api/bookmarks/no_such_id_at_all")
    assert r.status_code == 404


def test_bookmark_clear(client) -> None:
    lid = "abcdef0123456789"
    client.post(f"/api/bookmarks/{lid}")
    r = client.delete("/api/bookmarks")
    assert r.status_code == 200
    assert r.get_json()["cleared"] == 1
    assert client.get("/api/bookmarks").get_json() == []


def test_bookmark_export_returns_full_records(client) -> None:
    lid = "abcdef0123456789"
    client.post(f"/api/bookmarks/{lid}")
    r = client.get("/api/bookmarks/export")
    assert r.status_code == 200
    assert "Content-Disposition" in r.headers
    arr = r.get_json()
    assert len(arr) == 1
    rec = arr[0]
    assert rec["id_prefix"] == lid
    assert rec["url"].startswith("https://example.com/")


def test_bookmarks_persist_across_app_instances(tmp_path: Path) -> None:
    listings = tmp_path / "listings.parquet"
    pd.DataFrame([_listing("aaa1234567890bcd_x")]).to_parquet(listings, index=False)
    bookmarks = tmp_path / "bookmarks.json"
    static = tmp_path / "viz.html"
    static.write_text("x")
    photos = tmp_path / "photos"
    photos.mkdir()

    app1 = create_app(
        listings_path=listings, photos_dir=photos,
        multi_path=None, bookmarks_path=bookmarks, static_html_path=static,
    )
    c1 = app1.test_client()
    c1.post("/api/bookmarks/aaa1234567890bcd")
    assert json.loads(bookmarks.read_text()) == ["aaa1234567890bcd"]

    # Fresh app instance reads the saved file.
    app2 = create_app(
        listings_path=listings, photos_dir=photos,
        multi_path=None, bookmarks_path=bookmarks, static_html_path=static,
    )
    c2 = app2.test_client()
    assert c2.get("/api/bookmarks").get_json() == ["aaa1234567890bcd"]


def test_bookmark_store_atomic_write(tmp_path: Path) -> None:
    p = tmp_path / "bm.json"
    store = _BookmarkStore(p)
    store.add("a")
    store.add("b")
    store.remove("a")
    on_disk = json.loads(p.read_text())
    assert on_disk == ["b"]


def test_photos_route_path_traversal_rejected(tmp_path: Path) -> None:
    listings = tmp_path / "listings.parquet"
    pd.DataFrame([_listing("a")]).to_parquet(listings, index=False)
    photos = tmp_path / "photos"
    photos.mkdir()
    static = tmp_path / "viz.html"
    static.write_text("x")
    app = create_app(
        listings_path=listings, photos_dir=photos,
        multi_path=None, bookmarks_path=tmp_path / "bm.json",
        static_html_path=static,
    )
    c = app.test_client()
    # Slashes and ``..`` rejected:
    assert c.get("/raw/../etc/passwd").status_code in (400, 404)
    # Valid path that doesn't exist returns 404:
    assert c.get("/raw/zillow/photos/missing/photo_001.jpg").status_code == 404
