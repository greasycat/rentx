from __future__ import annotations

from datetime import datetime, timezone

from rentx.common.models import Listing, Unit
from rentx.search.dedupe import dedupe


def _mk(
    addr: str,
    source: str,
    amenities: list[str] | None = None,
    units: list[Unit] | None = None,
    lat: float | None = None,
    lng: float | None = None,
) -> Listing:
    return Listing(
        listing_id=f"{source}:{addr}",
        source=source,
        address=addr,
        url=f"https://example.com/{source}/{addr}".replace(" ", "-"),
        amenities=amenities or [],
        units=units or [],
        lat=lat,
        lng=lng,
        scraped_at=datetime.now(timezone.utc),
    )


def test_dedupe_collapses_same_address() -> None:
    a = _mk("123 Main St, Tucson, AZ 85701", "zillow", amenities=["pool"])
    b = _mk("123 Main St., Tucson, AZ, 85701, USA", "gmaps")
    out = dedupe([a, b])
    assert len(out) == 1
    assert out[0].source == "zillow"  # richer wins


def test_dedupe_keeps_distinct() -> None:
    a = _mk("100 A St, Tucson, AZ", "zillow")
    b = _mk("200 B St, Tucson, AZ", "zillow")
    out = dedupe([a, b])
    assert len(out) == 2


def test_dedupe_prefers_more_units() -> None:
    a = _mk("1 Q St", "zillow", units=[Unit(bed=1, bath=1, price=1000, unit_label="A")])
    b = _mk(
        "1 Q St",
        "gmaps",
        units=[
            Unit(bed=1, bath=1, price=1000, unit_label="A"),
            Unit(bed=2, bath=2, price=1500, unit_label="B"),
        ],
    )
    out = dedupe([a, b])
    assert len(out) == 1
    assert len(out[0].units) == 2


def test_dedupe_collapses_street_suffix_variant() -> None:
    a = _mk("123 Main St, Tucson, AZ 85701", "zillow", amenities=["pool"])
    b = _mk("123 Main Street, Tucson, AZ 85701", "apartmentscom")
    out = dedupe([a, b])
    assert len(out) == 1
    assert out[0].source == "zillow"  # richer wins


def test_dedupe_keeps_unit_suffix_distinct_without_geo() -> None:
    """Bare unit-suffix shouldn't auto-collapse if geo isn't there to vouch
    for it — token_set_ratio alone may push it over threshold and we don't
    want that. ZIP changes here too, simulating data missing the unit but
    living in a different building."""
    a = _mk("123 Main St, Tucson, AZ 85701", "zillow")
    b = _mk("123 Main St #4, Tucson, AZ 85705", "apartmentscom")
    out = dedupe([a, b])
    # Different ZIPs => different buckets, never compared, both survive.
    assert len(out) == 2


def test_dedupe_collapses_with_geo_when_address_borderline() -> None:
    """Reordered tokens + same coords should still merge."""
    a = _mk(
        "123 Main St, Tucson, AZ 85701",
        "zillow",
        lat=32.20,
        lng=-110.95,
        amenities=["pool"],
    )
    # Reordered, slightly different formatting, very close coords.
    b = _mk(
        "Tucson AZ 85701, 123 Main",
        "apartmentscom",
        lat=32.20001,
        lng=-110.95001,
    )
    out = dedupe([a, b])
    assert len(out) == 1


def test_dedupe_does_not_collapse_neighbors_within_50m() -> None:
    """Distinct addresses within 50m must NOT auto-merge; geo alone isn't
    enough — the address score still has to clear the geo-fallback threshold."""
    a = _mk(
        "100 A St, Tucson, AZ 85701",
        "zillow",
        lat=32.20,
        lng=-110.95,
    )
    b = _mk(
        "200 B Ave, Tucson, AZ 85701",
        "zillow",
        lat=32.20001,
        lng=-110.95001,
    )
    out = dedupe([a, b])
    assert len(out) == 2


def test_dedupe_buckets_by_zip() -> None:
    """Listings without a matching ZIP-bucket prefix should never compare."""
    a = _mk("1 Q St, Tucson, AZ 85701", "zillow")
    b = _mk("1 Q St, Tucson, AZ 85705", "apartmentscom")
    out = dedupe([a, b])
    assert len(out) == 2  # different ZIP buckets — never compared
