from __future__ import annotations

import json
from urllib.parse import quote

from rentx.search.query import SearchQuery
from rentx.search.sources.zillow import (
    _bounds_center,
    _bounds_size,
    _has_search_state,
    _lat_to_px,
    _lng_to_px,
    _query_from_state,
    _state_from_page_url,
)


def _build_url(state: dict) -> str:
    encoded = quote(json.dumps(state, separators=(",", ":")), safe="")
    return f"https://www.zillow.com/tucson-az/rentals/?searchQueryState={encoded}"


def test_state_from_url_roundtrip() -> None:
    state = {
        "mapBounds": {"west": -111.2, "south": 32.0, "east": -110.6, "north": 32.4},
        "filterState": {"mp": {"max": 1500}},
        "pagination": {"currentPage": 2},
    }
    url = _build_url(state)
    out = _state_from_page_url(url)
    assert out == state


def test_state_from_url_missing_param() -> None:
    assert _state_from_page_url("https://www.zillow.com/tucson-az/rentals/") is None


def test_state_from_url_garbage_json() -> None:
    bad = "https://www.zillow.com/tucson-az/rentals/?searchQueryState=%7Bnot-json"
    assert _state_from_page_url(bad) is None


def test_state_from_detail_page_url_no_state() -> None:
    url = "https://www.zillow.com/homedetails/123-Main/12345_zpid/"
    assert _state_from_page_url(url) is None


def test_query_from_state_extracts_bbox_clears_region() -> None:
    base = SearchQuery(
        region_slug="tucson-az",
        region_id=7481,
        price_max=1500,
        require_air_conditioning=True,
    )
    state = {
        "mapBounds": {"west": -111.2, "south": 32.0, "east": -110.6, "north": 32.4},
        "mapZoom": 14,
    }
    q = _query_from_state(base, state)
    assert q.bbox is not None
    assert q.bbox.west == -111.2
    assert q.bbox.north == 32.4
    assert q.region_id is None
    assert q.map_zoom == 14
    # base filters preserved
    assert q.price_max == 1500
    assert q.require_air_conditioning is True
    # always reset to page 1
    assert q.page == 1


def test_query_from_state_falls_back_to_default_zoom() -> None:
    base = SearchQuery(region_slug="tucson-az")  # default map_zoom=12
    state = {
        "mapBounds": {"west": -111.2, "south": 32.0, "east": -110.6, "north": 32.4},
    }
    q = _query_from_state(base, state)
    assert q.map_zoom == 12


def test_has_search_state_true_when_present() -> None:
    state = {"mapBounds": {"west": -111.2, "south": 32.0, "east": -110.6, "north": 32.4}}
    assert _has_search_state(_build_url(state))


def test_has_search_state_false_when_missing() -> None:
    assert not _has_search_state("https://www.zillow.com/homes/for_rent/")
    assert not _has_search_state("https://www.zillow.com/")


def test_bounds_center_and_size() -> None:
    import math

    b = {"west": -111.2, "south": 32.0, "east": -110.6, "north": 32.4}
    cx, cy = _bounds_center(b)
    assert math.isclose(cx, -110.9)
    assert math.isclose(cy, 32.2)
    w, h = _bounds_size(b)
    assert math.isclose(w, 0.6)
    assert math.isclose(h, 0.4)


def test_lng_to_px_zoom0_at_extents() -> None:
    # At zoom 0, world is 256 px wide. Lng -180 → 0 px, lng +180 → 256 px.
    assert abs(_lng_to_px(-180.0, 0)) < 1e-6
    assert abs(_lng_to_px(180.0, 0) - 256.0) < 1e-6
    assert abs(_lng_to_px(0.0, 0) - 128.0) < 1e-6


def test_lng_to_px_zoom_doubles() -> None:
    # Doubling zoom doubles pixels.
    assert _lng_to_px(0.0, 1) == _lng_to_px(0.0, 0) * 2
    assert _lng_to_px(0.0, 12) == _lng_to_px(0.0, 0) * (2**12)


def test_lat_to_px_equator_is_half_world() -> None:
    # At lat 0, mercator y is exactly half the world height.
    for z in (0, 5, 12, 18):
        world = 256 * (2**z)
        assert abs(_lat_to_px(0.0, z) - world / 2.0) < 1e-6


def test_lat_to_px_tucson_in_northern_hemisphere() -> None:
    # Northern latitudes have smaller mercator y (closer to top of world).
    # World top = 0; equator = world/2. So mid-northern lat < world/2.
    for z in (10, 12, 14):
        world = 256 * (2**z)
        assert _lat_to_px(32.2, z) < world / 2.0


def test_query_from_state_no_mapbounds() -> None:
    base = SearchQuery(region_slug="tucson-az")
    q = _query_from_state(base, {"filterState": {}})
    assert q.bbox is None
    assert q.region_id is None
