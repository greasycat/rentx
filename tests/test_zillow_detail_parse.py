from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from rentx.common.models import Listing
from rentx.review.sources.zillow import parse_detail

FIXTURE = Path(__file__).parent / "fixtures" / "zillow_detail.html"


def _seed_listing() -> Listing:
    return Listing(
        listing_id="zlid-test",
        source="zillow",
        name="Sunset Villas",
        address="456 Sunset Blvd, Tucson, AZ 85702",
        url="https://www.zillow.com/b/sunset-villas-tucson-az/abc-zpid/",
        scraped_at=datetime.now(timezone.utc),
    )


def test_parse_detail_units() -> None:
    html = FIXTURE.read_text()
    enriched, _, _photos = parse_detail(html, _seed_listing())
    # Studio (1 plan) + 2 explicit subunits under "1 Bed" floor plan.
    assert len(enriched.units) == 3
    studio = enriched.units[0]
    assert studio.bed == 0
    assert studio.price == 1100
    assert studio.unit_label == "Studio A"
    assert studio.available_from is not None and studio.available_from.year == 2026
    a2 = next(u for u in enriched.units if u.unit_label == "A2")
    assert a2.price == 1350
    a3 = next(u for u in enriched.units if u.unit_label == "A3")
    assert a3.price == 1400


def test_parse_detail_amenities_and_flags() -> None:
    enriched, _, _ = parse_detail(FIXTURE.read_text(), _seed_listing())
    assert "air_conditioning" in enriched.amenities
    assert "pool" in enriched.amenities
    assert "gym" in enriched.amenities  # "Fitness Center" -> gym
    assert "pet_friendly" in enriched.amenities
    assert enriched.pet_policy and "dogs" in enriched.pet_policy.lower()
    assert enriched.parking and "parking" in enriched.parking.lower()
    assert enriched.utilities_included == ["water", "trash"]
    assert enriched.photo_count == 12
    assert enriched.enriched_at is not None


def test_parse_detail_agent() -> None:
    enriched, _, _ = parse_detail(FIXTURE.read_text(), _seed_listing())
    assert enriched.agent is not None
    assert enriched.agent.name == "Jane Doe"
    assert enriched.agent.phone == "+1-555-555-1212"
    # Email must be discovered from mailto: in HTML body.
    assert enriched.agent.email == "leasing@sunset.example"
    assert enriched.agent_email_status == "direct"


def test_parse_detail_reviews() -> None:
    _, reviews, _ = parse_detail(FIXTURE.read_text(), _seed_listing())
    # Three review entries in the fixture; orchestrator drops the short one
    # later via normalize.is_valid. Parser itself preserves all of them.
    assert len(reviews) == 3
    assert any("Roaches" in r.text for r in reviews)
    pos = next(r for r in reviews if r.rating == 5)
    assert pos.date is not None and pos.date.year == 2026
    rel = next(r for r in reviews if r.rating == 1)
    assert rel.date is not None  # "3 months ago" parsed


def test_parse_detail_returns_seed_when_no_next_data() -> None:
    listing = _seed_listing()
    out, reviews, photos = parse_detail("<html>nothing here</html>", listing)
    assert out == listing
    assert reviews == []
    assert photos == []


def test_parse_detail_extracts_photo_urls() -> None:
    _, _, photos = parse_detail(FIXTURE.read_text(), _seed_listing())
    # Fixture has no photos block; add one inline:
    extra = (
        '<script id="__NEXT_DATA__" type="application/json">'
        '{"props":{"pageProps":{"componentProps":{"x":{"responsivePhotos":['
        '{"mixedSources":{"jpeg":[{"url":"https://photos.zillowstatic.com/a-large.jpg","width":1024},'
        '{"url":"https://photos.zillowstatic.com/a-small.jpg","width":384}]}},'
        '{"url":"https://photos.zillowstatic.com/b.jpg"},'
        '"https://photos.zillowstatic.com/c.jpg"'
        "]}}}}}</script>"
    )
    _, _, photos2 = parse_detail(extra, _seed_listing())
    assert photos2 == [
        "https://photos.zillowstatic.com/a-large.jpg",
        "https://photos.zillowstatic.com/b.jpg",
        "https://photos.zillowstatic.com/c.jpg",
    ]
    # Original fixture has no photos arrays, so list is empty.
    assert photos == []
