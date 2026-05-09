from __future__ import annotations

from pathlib import Path

from rentx.search.query import BBox, SearchQuery, apartmentscom_search_url
from rentx.search.sources.apartmentscom import paginate_url, parse_search_results

FIXTURE = Path(__file__).parent / "fixtures" / "apartmentscom_search_results.html"


def test_parse_yields_two_listings() -> None:
    listings = parse_search_results(FIXTURE.read_text())
    assert len(listings) == 2
    by_name = {ll.name: ll for ll in listings}
    assert {"Sahara", "Agave 350"} <= by_name.keys()


def test_listing_geo_and_address() -> None:
    listings = parse_search_results(FIXTURE.read_text())
    by_name = {ll.name: ll for ll in listings}
    sahara = by_name["Sahara"]
    assert sahara.address.startswith("919 N Stone Ave")
    assert sahara.lat is not None and abs(sahara.lat - 32.23353) < 1e-4
    assert sahara.lng is not None and abs(sahara.lng - -110.9729) < 1e-3
    assert sahara.url.endswith("/sahara-tucson-az/z50xyrz")


def test_listing_units_and_amenities() -> None:
    listings = parse_search_results(FIXTURE.read_text())
    by_name = {ll.name: ll for ll in listings}
    sahara = by_name["Sahara"]
    # Studio and 1-bedroom present in the placard's bedRentBox table.
    beds = sorted({u.bed for u in sahara.units if u.bed is not None})
    assert 0 in beds  # studio
    assert 1 in beds
    assert all(u.price and u.price > 0 for u in sahara.units)
    assert "pool" in sahara.amenities
    assert "gym" in sahara.amenities  # "Fitness Center" -> gym


def test_listing_agent_phone() -> None:
    listings = parse_search_results(FIXTURE.read_text())
    by_name = {ll.name: ll for ll in listings}
    sahara = by_name["Sahara"]
    assert sahara.agent is not None
    assert sahara.agent.phone is not None
    assert sahara.agent.phone.isdigit()


def test_listing_photo_count() -> None:
    listings = parse_search_results(FIXTURE.read_text())
    for ll in listings:
        assert isinstance(ll.photo_count, int) and ll.photo_count > 0


def test_search_url_builds_slug_path() -> None:
    q = SearchQuery(region_slug="tucson-az", price_max=1300, beds_min=2, pets_allowed=True)
    url = apartmentscom_search_url(q)
    assert url == "https://www.apartments.com/tucson-az/under-1300/min-2-bedrooms/pet-friendly/"


def test_search_url_pagination() -> None:
    q = SearchQuery(region_slug="tucson-az", price_max=1300, page=3)
    url = apartmentscom_search_url(q)
    assert url.endswith("/under-1300/3/")


def test_search_url_no_filters() -> None:
    q = SearchQuery(region_slug="tucson-az")
    assert apartmentscom_search_url(q) == "https://www.apartments.com/tucson-az/"


def test_bbox_dataclass_unused_in_url_build() -> None:
    """Slug crawler can't ask the server for a bbox-bounded result; the
    bbox is applied client-side in the source. URL builder ignores it."""
    bbox = BBox(west=-111.1, south=32.0, east=-110.7, north=32.4)
    q = SearchQuery(region_slug="tucson-az", bbox=bbox, price_max=1300)
    url = apartmentscom_search_url(q)
    assert "bb=" not in url


def test_paginate_url_page1_unchanged() -> None:
    base = "https://www.apartments.com/tucson-az/under-1300/?bb=q63k47ju2LjlouutD"
    assert paginate_url(base, 1) == base


def test_paginate_url_inserts_page_segment_before_query() -> None:
    base = "https://www.apartments.com/tucson-az/under-1300/?bb=t9nhstyy1Lp41976B"
    out = paginate_url(base, 3)
    assert out == (
        "https://www.apartments.com/tucson-az/under-1300/3/?bb=t9nhstyy1Lp41976B"
    )


def test_paginate_url_normalizes_existing_page_segment() -> None:
    """A tile URL captured on page 2 should still paginate cleanly."""
    base = "https://www.apartments.com/tucson-az/under-1300/2/?bb=ABC"
    assert paginate_url(base, 1) == "https://www.apartments.com/tucson-az/under-1300/?bb=ABC"
    assert paginate_url(base, 4) == "https://www.apartments.com/tucson-az/under-1300/4/?bb=ABC"


def test_paginate_url_no_query_string() -> None:
    base = "https://www.apartments.com/tucson-az/"
    assert paginate_url(base, 5) == "https://www.apartments.com/tucson-az/5/"
