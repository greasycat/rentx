from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

from rentx.search.query import BBox, SearchQuery, next_page, zillow_search_url


def _decode(url: str) -> dict:
    qs = parse_qs(urlsplit(url).query)
    return json.loads(qs["searchQueryState"][0])


def test_url_basic() -> None:
    q = SearchQuery(region_slug="tucson-az", users_search_term="Tucson AZ")
    url = zillow_search_url(q)
    assert url.startswith("https://www.zillow.com/tucson-az/rentals/?searchQueryState=")
    state = _decode(url)
    assert state["isMapVisible"] is True
    assert state["isListVisible"] is True
    assert state["filterState"]["fr"]["value"] is True
    assert state["usersSearchTerm"] == "Tucson AZ"
    assert state["pagination"] == {}


def test_url_with_filters_and_bbox() -> None:
    q = SearchQuery(
        region_slug="tucson-az",
        bbox=BBox(west=-111.2, south=32.0, east=-110.6, north=32.4),
        price_max=1500,
        beds_min=1,
        require_air_conditioning=True,
        pets_allowed=True,
        region_id=7481,
    )
    state = _decode(zillow_search_url(q))
    assert state["filterState"]["mp"] == {"max": 1500}
    assert state["filterState"]["beds"] == {"min": 1}
    assert state["filterState"]["ac"] == {"value": True}
    assert state["filterState"]["pets"] == {"value": 1}
    assert state["mapBounds"] == {
        "west": -111.2,
        "east": -110.6,
        "south": 32.0,
        "north": 32.4,
    }
    assert state["regionSelection"] == [{"regionId": 7481, "regionType": 6}]


def test_pagination() -> None:
    q = SearchQuery(region_slug="tucson-az")
    q2 = next_page(q)
    assert q2.page == 2
    state = _decode(zillow_search_url(q2))
    assert state["pagination"] == {"currentPage": 2}
