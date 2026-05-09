from __future__ import annotations

import json
from pathlib import Path

from rentx.search.sources.zillow import parse_search_results

FIXTURE = Path(__file__).parent / "fixtures" / "zillow_search_results.json"


def test_parse_fixture() -> None:
    payload = json.loads(FIXTURE.read_text())
    listings = parse_search_results(payload)
    assert len(listings) == 2  # third card has no detailUrl, skipped
    by_addr = {ll.address: ll for ll in listings}

    a = by_addr["123 Main St, Tucson, AZ 85701"]
    assert a.source == "zillow"
    assert a.url.startswith("https://www.zillow.com/")
    assert a.name == "Test Apartments"
    assert a.lat == 32.2
    assert a.lng == -110.9
    assert len(a.units) == 1
    assert a.units[0].price == 1200
    assert "air_conditioning" in a.amenities
    assert "in_unit_laundry" in a.amenities

    b = by_addr["456 Sunset Blvd, Tucson, AZ 85702"]
    assert len(b.units) == 2
    assert b.units[0].unit_label == "A2"
    assert b.units[1].price == 1800
    assert "pool" in b.amenities
    assert "gym" in b.amenities  # "fitness center" -> gym
    assert "pet_friendly" in b.amenities
