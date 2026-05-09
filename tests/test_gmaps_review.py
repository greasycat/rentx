from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from rentx.common.config import Settings
from rentx.common.models import Listing
from rentx.review.sources.gmaps import (
    GMapsClient,
    GMapsReviewSource,
    _aggregate_from_details,
    _candidate_matches_listing,
    _reviews_from_details,
)


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path,
        google_place_api="fake-key",
    )


def _listing(lid: str = "L1", lat: float | None = 32.20, lng: float | None = -110.95) -> Listing:
    return Listing(
        listing_id=lid,
        source="apartmentscom",
        name="Sahara Apartments",
        address="919 N Stone Ave, Tucson, AZ 85705",
        lat=lat,
        lng=lng,
        url="https://example.com/x",
        scraped_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )


def test_reviews_from_details_extracts_text_and_metadata() -> None:
    details = {
        "rating": 3.8,
        "user_ratings_total": 259,
        "reviews": [
            {
                "author_name": "Jane R.",
                "rating": 5,
                "time": 1765832412,
                "text": "Great place to live, friendly staff.",
            },
            {"text": ""},  # filtered out
            {"author_name": "no text here"},  # filtered out
        ],
    }
    out = _reviews_from_details(details, "L1")
    assert len(out) == 1
    r = out[0]
    assert r.text.startswith("Great place")
    assert r.rating == 5
    assert r.author_handle == "Jane R."
    assert r.date is not None and r.date.year >= 2025
    assert r.source == "gmaps"


def test_aggregate_from_details_pulls_rating_and_count() -> None:
    rating, count = _aggregate_from_details(
        {"rating": 4.2, "user_ratings_total": 37, "reviews": []}
    )
    assert rating == 4.2
    assert count == 37


def test_candidate_matches_listing_geo_close() -> None:
    listing = _listing()
    candidate = {"geometry": {"location": {"lat": 32.2001, "lng": -110.9501}}}
    assert _candidate_matches_listing(candidate, listing)


def test_candidate_matches_listing_geo_far_rejected() -> None:
    listing = _listing()
    far = {"geometry": {"location": {"lat": 32.50, "lng": -110.50}}}
    assert not _candidate_matches_listing(far, listing)


def test_candidate_matches_listing_no_geo_passes() -> None:
    listing = _listing(lat=None, lng=None)
    assert _candidate_matches_listing({"geometry": {}}, listing)


def test_client_caches_find_place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings(tmp_path)
    settings.ensure_dirs()
    client = GMapsClient(settings)
    calls = {"n": 0}

    def fake_get(url: str, params: dict[str, str]) -> dict:
        calls["n"] += 1
        return {
            "candidates": [
                {
                    "place_id": "ChIJabc",
                    "name": "Sahara Apartments",
                    "geometry": {"location": {"lat": 32.20, "lng": -110.95}},
                    "formatted_address": "919 N Stone Ave",
                }
            ],
            "status": "OK",
        }

    monkeypatch.setattr(client, "_http_get", fake_get)

    a = client.find_place("Sahara", "919 N Stone Ave")
    b = client.find_place("Sahara", "919 N Stone Ave")
    assert a is not None and a["place_id"] == "ChIJabc"
    assert calls["n"] == 1  # second call hit disk cache, no extra HTTP
    assert b == a


def test_client_caches_misses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Negative result is cached too — never charge twice on a known miss."""
    settings = _settings(tmp_path)
    settings.ensure_dirs()
    client = GMapsClient(settings)
    calls = {"n": 0}

    def fake_get(url: str, params: dict[str, str]) -> dict:
        calls["n"] += 1
        return {"candidates": [], "status": "ZERO_RESULTS"}

    monkeypatch.setattr(client, "_http_get", fake_get)

    assert client.find_place("Nonexistent", "Nowhere") is None
    assert client.find_place("Nonexistent", "Nowhere") is None
    assert calls["n"] == 1


def test_client_caches_place_details(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings(tmp_path)
    settings.ensure_dirs()
    client = GMapsClient(settings)
    calls = {"n": 0}

    def fake_get(url: str, params: dict[str, str]) -> dict:
        calls["n"] += 1
        return {
            "result": {"name": "X", "rating": 4.0, "reviews": []},
            "status": "OK",
        }

    monkeypatch.setattr(client, "_http_get", fake_get)
    assert client.place_details("ChIJabc")["rating"] == 4.0
    client.place_details("ChIJabc")
    assert calls["n"] == 1


def test_place_details_sort_creates_separate_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``most_relevant`` and ``newest`` keys never collide on disk."""
    settings = _settings(tmp_path)
    settings.ensure_dirs()
    client = GMapsClient(settings)
    seen_sorts: list[str] = []

    def fake_get(url: str, params: dict[str, str]) -> dict:
        seen_sorts.append(params["reviews_sort"])
        return {
            "result": {"rating": 4.0, "reviews": [{"time": int(params["reviews_sort"] == "newest")}]},
            "status": "OK",
        }

    monkeypatch.setattr(client, "_http_get", fake_get)
    a = client.place_details("ChIJabc", "most_relevant")
    b = client.place_details("ChIJabc", "newest")
    assert a is not None and b is not None
    assert a["reviews"][0]["time"] == 0  # most_relevant fixture marker
    assert b["reviews"][0]["time"] == 1  # newest fixture marker
    assert seen_sorts == ["most_relevant", "newest"]
    # Re-call: both should hit cache; HTTP function not called again.
    client.place_details("ChIJabc", "most_relevant")
    client.place_details("ChIJabc", "newest")
    assert seen_sorts == ["most_relevant", "newest"]


def test_collect_reviews_dedupes_overlap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Calls both sort modes and dedupes reviews that appear in both."""
    settings = _settings(tmp_path)
    settings.ensure_dirs()
    client = GMapsClient(settings)
    relevant = {
        "rating": 4.5,
        "user_ratings_total": 50,
        "reviews": [
            {"time": 100, "text": "Shared review."},
            {"time": 200, "text": "Only in relevant."},
        ],
    }
    newest = {
        "rating": 4.5,
        "user_ratings_total": 50,
        "reviews": [
            {"time": 100, "text": "Shared review."},
            {"time": 300, "text": "Only in newest."},
        ],
    }

    def fake_get(url: str, params: dict[str, str]) -> dict:
        return {
            "result": relevant if params["reviews_sort"] == "most_relevant" else newest,
            "status": "OK",
        }

    monkeypatch.setattr(client, "_http_get", fake_get)
    details, merged = client.collect_reviews("ChIJabc")
    assert details["rating"] == 4.5
    texts = [r["text"] for r in merged]
    # 3 unique reviews from 2x5 inputs after dedup of the shared one.
    assert len(merged) == 3
    assert "Shared review." in texts
    assert "Only in relevant." in texts
    assert "Only in newest." in texts


def test_place_details_rejects_unknown_sort(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings.ensure_dirs()
    client = GMapsClient(settings)
    with pytest.raises(ValueError, match="unknown sort"):
        client.place_details("ChIJabc", "highest")


@pytest.mark.asyncio
async def test_source_enrich_one_merges_rating_and_reviews(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    settings.ensure_dirs()
    src = GMapsReviewSource(settings)

    monkeypatch.setattr(
        src.client,
        "find_place",
        lambda name, address: {
            "place_id": "ChIJabc",
            "geometry": {"location": {"lat": 32.20, "lng": -110.95}},
        },
    )
    monkeypatch.setattr(
        src.client,
        "collect_reviews",
        lambda pid: (
            {"rating": 4.5, "user_ratings_total": 100},
            [
                {
                    "text": "Lovely place. Quiet and well-managed.",
                    "rating": 5,
                    "author_name": "X",
                    "time": 1700000000,
                }
            ],
        ),
    )

    listing = _listing()
    out_l, out_revs = src._enrich_one(listing, 1, 1)
    assert out_l.avg_rating == 4.5  # listing.avg_rating was None, gmaps fills
    assert out_l.review_count == 100
    assert out_l.enriched_at is not None
    assert len(out_revs) == 1
    assert out_revs[0].source == "gmaps"


@pytest.mark.asyncio
async def test_source_does_not_overwrite_existing_avg_rating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Primary source's rating wins; gmaps only fills when None."""
    settings = _settings(tmp_path)
    settings.ensure_dirs()
    src = GMapsReviewSource(settings)
    monkeypatch.setattr(
        src.client,
        "find_place",
        lambda name, address: {"place_id": "ChIJabc", "geometry": {}},
    )
    monkeypatch.setattr(
        src.client,
        "collect_reviews",
        lambda pid: ({"rating": 3.0, "user_ratings_total": 5}, []),
    )

    listing = _listing().model_copy(update={"avg_rating": 4.7, "review_count": 30})
    out_l, _ = src._enrich_one(listing, 1, 1)
    assert out_l.avg_rating == 4.7  # preserved
    assert out_l.review_count == 30


def test_source_requires_api_key(tmp_path: Path) -> None:
    s = Settings(data_dir=tmp_path, google_place_api=None)
    with pytest.raises(RuntimeError, match="GOOGLE_PLACE_API"):
        GMapsReviewSource(s)


def test_cache_files_have_predictable_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cache should land on disk and be re-readable across a fresh client."""
    settings = _settings(tmp_path)
    settings.ensure_dirs()

    c1 = GMapsClient(settings)
    monkeypatch.setattr(
        c1, "_http_get",
        lambda u, p: {"candidates": [{"place_id": "p1"}], "status": "OK"},
    )
    c1.find_place("name", "addr")

    # New client instance: should still see the cached value.
    c2 = GMapsClient(settings)
    fired = {"n": 0}

    def boom(*a, **kw):
        fired["n"] += 1
        raise AssertionError("should not be called")

    monkeypatch.setattr(c2, "_http_get", boom)
    candidate = c2.find_place("name", "addr")
    assert candidate == {"place_id": "p1"}
    assert fired["n"] == 0


def test_cache_dir_layout(tmp_path: Path) -> None:
    """find/details split into separate dirs under raw/gmaps/."""
    s = _settings(tmp_path)
    s.ensure_dirs()
    GMapsClient(s)
    assert (tmp_path / "raw" / "gmaps" / "findplace").is_dir()
    assert (tmp_path / "raw" / "gmaps" / "details").is_dir()


def test_find_place_handles_http_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Network error returns None and is NOT cached (so a retry can succeed)."""
    settings = _settings(tmp_path)
    settings.ensure_dirs()
    client = GMapsClient(settings)

    def boom(url: str, params: dict[str, str]) -> dict:
        raise OSError("network down")

    monkeypatch.setattr(client, "_http_get", boom)
    assert client.find_place("X", "Y") is None
    # Ensure no cache file was written.
    assert not list((tmp_path / "raw" / "gmaps" / "findplace").iterdir())


def test_find_place_skips_empty_query(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings.ensure_dirs()
    client = GMapsClient(settings)
    assert client.find_place("", "") is None


def test_aggregate_from_details_handles_missing() -> None:
    rating, count = _aggregate_from_details({})
    assert rating is None
    assert count is None


def test_full_cache_round_trip_persists_response_for_audit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cache files preserve raw response so we can inspect later."""
    settings = _settings(tmp_path)
    settings.ensure_dirs()
    client = GMapsClient(settings)
    raw = {"candidates": [{"place_id": "p"}], "status": "OK", "extra": "data"}
    monkeypatch.setattr(client, "_http_get", lambda u, p: raw)
    client.find_place("a", "b")

    cache_files = list((tmp_path / "raw" / "gmaps" / "findplace").glob("*.json"))
    assert len(cache_files) == 1
    cached = json.loads(cache_files[0].read_text())
    assert cached["raw"] == raw
    assert cached["candidate"] == raw["candidates"][0]
