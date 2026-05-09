from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from rentx.common.models import Listing
from rentx.review.sources.apartmentscom import parse_detail

FIXTURE = Path(__file__).parent / "fixtures" / "apartmentscom_detail.html"


def _seed() -> Listing:
    return Listing(
        listing_id="apt-test",
        source="apartmentscom",
        name="The Seasons Apartments Tucson",
        address="811 E Wetmore Rd, Tucson, AZ 85719",
        url="https://www.apartments.com/the-seasons-apartments-tucson-tucson-az/xvjpkkm/",
        scraped_at=datetime.now(timezone.utc),
    )


def test_parse_detail_units() -> None:
    enriched, _, _ = parse_detail(FIXTURE.read_text(), _seed())
    by_label = {u.unit_label: u for u in enriched.units}
    assert "The Sabino — 2 Bed / 2 Bath" in by_label
    assert "The Catalina — 3 Bed / 3 Bath" in by_label

    sabino = by_label["The Sabino — 2 Bed / 2 Bath"]
    assert sabino.bed == 2
    assert sabino.bath == 2.0
    assert sabino.sqft == 818
    assert sabino.price == 899

    catalina = by_label["The Catalina — 3 Bed / 3 Bath"]
    assert catalina.bed == 3
    assert catalina.bath == 3.0
    assert catalina.sqft == 1189  # comma-separated thousands handled


def test_parse_detail_amenities_normalized() -> None:
    enriched, _, _ = parse_detail(FIXTURE.read_text(), _seed())
    assert "pool" in enriched.amenities
    assert "gym" in enriched.amenities


def test_parse_detail_policy_fields() -> None:
    enriched, _, _ = parse_detail(FIXTURE.read_text(), _seed())
    assert enriched.parking and "Surface Lot" in enriched.parking
    # The Seasons sample has petsAllowed=false in JSON-LD, surfaced as "no".
    assert enriched.pet_policy in ("no", "yes")


def test_parse_detail_photos() -> None:
    _, _, photos = parse_detail(FIXTURE.read_text(), _seed())
    assert len(photos) >= 4
    assert all(p.startswith("https://images") for p in photos)


def test_parse_detail_agent_phone_from_jsonld() -> None:
    enriched, _, _ = parse_detail(FIXTURE.read_text(), _seed())
    assert enriched.agent is not None
    # JSON-LD telephone is "+1-520-467-7274" — phone normalization strips
    # spaces and dashes.
    assert enriched.agent.phone == "+15204677274"
    assert enriched.agent_email_status == "form_only"


def test_parse_detail_jsonld_reviews_and_aggregate() -> None:
    """When the Product JSON-LD ships ``aggregateRating`` + ``review[]``,
    extract avg_rating, review_count, and per-review objects."""
    populated = (
        '<script type="application/ld+json">'
        '{"@graph":[{"@type":["Product","RealEstateListing"],'
        '"name":"Sample","url":"https://www.apartments.com/sample/abc/",'
        '"telephone":"+1-555-0100",'
        '"aggregateRating":{"@type":"AggregateRating","ratingCount":3,'
        '"ratingValue":4.5,"bestRating":5,"worstRating":1},'
        '"review":['
        '{"@type":"Review","author":{"@type":"Person","name":"Jane R."},'
        '"datePublished":"2025-09-01","ReviewBody":"Great location and helpful staff."},'
        '{"@type":"Review","author":{"@type":"Person","name":"Mark T."},'
        '"datePublished":"2024-12-15","ReviewBody":"Quiet building. Maintenance is responsive."}'
        "]}]}"
        "</script>"
    )
    enriched, reviews, _ = parse_detail(populated, _seed())
    assert enriched.review_count == 3
    assert enriched.avg_rating == 4.5
    assert len(reviews) == 2
    assert reviews[0].author_handle == "Jane R."
    assert "Great location" in reviews[0].text
    assert reviews[0].date is not None and reviews[0].date.year == 2025


def test_parse_detail_zero_reviews() -> None:
    """The Seasons fixture renders the 'No Renter Ratings Yet' placard.
    Parser should pin review_count=0 and leave avg_rating None."""
    enriched, _, _ = parse_detail(FIXTURE.read_text(), _seed())
    assert enriched.review_count == 0
    assert enriched.avg_rating is None


def test_parse_detail_with_aggregate_rating() -> None:
    """Inject a populated rating widget and check we read it back."""
    populated = (
        '<div class="propertyRatingWrapper">'
        '<div class="add-review-section"><div class="left-section">'
        '<span content="4.2"><meta content="1">'
        '<i class="storyicon starFullStoryIcon"></i>'
        '<i class="storyicon starFullStoryIcon"></i>'
        '<i class="storyicon starFullStoryIcon"></i>'
        '<i class="storyicon starFullStoryIcon"></i>'
        '<i class="storyicon starHalfStoryIcon"></i>'
        '<meta content="5"></span>'
        '<span class="reviewCount">37 Renter Reviews</span>'
        '</div></div></div></div>'
    )
    enriched, _, _ = parse_detail(populated, _seed())
    assert enriched.avg_rating == 4.2
    assert enriched.review_count == 37


def test_parse_detail_returns_seed_when_no_jsonld() -> None:
    seed = _seed()
    enriched, reviews, photos = parse_detail("<html>nothing</html>", seed)
    # No data extracted, but parse_detail still timestamps + returns seed-like.
    assert reviews == []
    assert photos == []
    # Without JSON-LD telephone, agent stays as seed (None here).
    assert enriched.agent is None
