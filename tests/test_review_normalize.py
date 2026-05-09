from __future__ import annotations

from datetime import datetime, timezone

from rentx.common.models import Review
from rentx.review.normalize import dedupe, is_valid, parse_date


def _mk(text: str, listing_id: str = "L1") -> Review:
    return Review(
        review_id="placeholder",
        listing_id=listing_id,
        source="zillow",
        text=text,
    )


def test_is_valid_rejects_short() -> None:
    assert not is_valid("too short")
    assert not is_valid("")
    assert not is_valid("   ")


def test_is_valid_rejects_repetitive() -> None:
    assert not is_valid("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")


def test_is_valid_accepts_real_review() -> None:
    assert is_valid(
        "Great little apartment with friendly staff and quick maintenance response."
    )


def test_dedupe_same_text_same_listing() -> None:
    a = _mk("Wonderful place, would rent again, very clean and quiet.")
    b = _mk("Wonderful place, would rent again, very clean and quiet.")
    out = dedupe([a, b])
    assert len(out) == 1
    assert out[0].review_id != "placeholder"


def test_dedupe_distinct_listings_kept() -> None:
    a = _mk("Wonderful place, very clean, would rent again here.", listing_id="L1")
    b = _mk("Wonderful place, very clean, would rent again here.", listing_id="L2")
    out = dedupe([a, b])
    assert len(out) == 2


def test_parse_absolute_date() -> None:
    d = parse_date("2026-04-10")
    assert d is not None and d.year == 2026 and d.month == 4
    assert d.tzinfo is not None


def test_parse_relative_date() -> None:
    d = parse_date("3 months ago")
    assert d is not None
    # Sanity: should land in the past relative to now.
    assert d < datetime.now(timezone.utc)


def test_parse_none_or_garbage() -> None:
    assert parse_date(None) is None
    assert parse_date("") is None
