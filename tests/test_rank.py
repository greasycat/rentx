from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd

from rentx.common.models import Listing, Unit
from rentx.rank.rank import (
    FilterConfig,
    Weights,
    _cat_class,
    _has_negative_topic,
    _min_unit_price,
    filter_for_cats,
    parse_weights_csv,
    rank,
)


def _row(
    lid: str,
    *,
    cats_allowed: bool | None = None,
    dogs_allowed: bool | None = None,
    amenities: list[str] | None = None,
    units: list[Unit] | None = None,
    avg_rating: float | None = None,
    review_count: int | None = None,
    sentiment_mean: float | None = None,
    top_topics: list[str] | None = None,
    photo_count: int | None = None,
    name: str | None = None,
) -> dict:
    return Listing(
        listing_id=lid,
        source="zillow",
        name=name or lid,
        address=f"{lid} test st",
        url=f"https://example.com/{lid}",
        cats_allowed=cats_allowed,
        dogs_allowed=dogs_allowed,
        amenities=amenities or [],
        units=units or [],
        avg_rating=avg_rating,
        review_count=review_count,
        sentiment_mean=sentiment_mean,
        top_topics=top_topics or [],
        photo_count=photo_count,
        scraped_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    ).flat_row()


def _frame(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows)


def test_cat_class_explicit() -> None:
    assert _cat_class(pd.Series(_row("a", cats_allowed=True))) == "cats"
    assert _cat_class(pd.Series(_row("b", cats_allowed=False, dogs_allowed=False))) == "no_pets"
    assert (
        _cat_class(pd.Series(_row("c", cats_allowed=False, dogs_allowed=True)))
        == "dogs_implies_cats"
    )


def test_cat_class_amenity_only() -> None:
    row = _row("a", amenities=["pet_friendly"])
    assert _cat_class(pd.Series(row)) == "amenity_only"


def test_cat_class_unknown() -> None:
    assert _cat_class(pd.Series(_row("a"))) == "unknown"


def test_filter_for_cats_drops_no_pets() -> None:
    df = _frame(
        [
            _row("ok1", cats_allowed=True),
            _row("ok2", dogs_allowed=True),
            _row("amen", amenities=["pet_friendly"]),
            _row("unk"),
            _row("bad", cats_allowed=False, dogs_allowed=False),
        ]
    )
    out = filter_for_cats(df, include_unknown=True)
    assert set(out["listing_id"]) == {"ok1", "ok2", "amen", "unk"}


def test_filter_for_cats_strict_drops_unknown() -> None:
    df = _frame(
        [
            _row("ok1", cats_allowed=True),
            _row("unk"),
            _row("bad", cats_allowed=False, dogs_allowed=False),
        ]
    )
    out = filter_for_cats(df, include_unknown=False)
    assert list(out["listing_id"]) == ["ok1"]


def test_min_unit_price_picks_cheapest() -> None:
    units = [
        Unit(price=1500).model_dump(mode="json"),
        Unit(price=900).model_dump(mode="json"),
        Unit().model_dump(mode="json"),  # no price
    ]
    assert _min_unit_price(units) == 900.0


def test_has_negative_topic() -> None:
    assert _has_negative_topic(["staff", "noise"]) is True
    assert _has_negative_topic(["staff", "value"]) is False
    assert _has_negative_topic(None) is False


def test_rank_orders_by_composite_score() -> None:
    # higher rating + sentiment + review volume should win
    great = _row(
        "great",
        cats_allowed=True,
        avg_rating=4.8,
        review_count=200,
        sentiment_mean=0.7,
        photo_count=20,
        units=[Unit(price=900, bed=1).model_dump(mode="json")],
    )
    mid = _row(
        "mid",
        cats_allowed=True,
        avg_rating=3.5,
        review_count=20,
        sentiment_mean=0.1,
        photo_count=5,
        units=[Unit(price=1200, bed=1).model_dump(mode="json")],
    )
    bad = _row(
        "bad",
        cats_allowed=True,
        avg_rating=2.0,
        review_count=5,
        sentiment_mean=-0.4,
        top_topics=["roaches", "noise"],
        units=[Unit(price=1500, bed=1).model_dump(mode="json")],
    )
    out = rank(_frame([bad, mid, great]))
    assert list(out["listing_id"]) == ["great", "mid", "bad"]
    assert out.iloc[0]["score"] > out.iloc[-1]["score"]


def test_rank_no_pets_filtered_out() -> None:
    rows = [
        _row("ok", cats_allowed=True, avg_rating=3.0),
        _row("nope", cats_allowed=False, dogs_allowed=False, avg_rating=5.0),
    ]
    out = rank(_frame(rows))
    assert list(out["listing_id"]) == ["ok"]


def test_rank_bed_filter() -> None:
    rows = [
        _row("studio", cats_allowed=True, units=[Unit(bed=0).model_dump(mode="json")]),
        _row("two_br", cats_allowed=True, units=[Unit(bed=2).model_dump(mode="json")]),
    ]
    out = rank(_frame(rows), filt=FilterConfig(require_cats=True, bed_min=1))
    assert list(out["listing_id"]) == ["two_br"]


def test_rank_price_filter_keeps_unknown_price() -> None:
    rows = [
        _row("cheap", cats_allowed=True, units=[Unit(price=900).model_dump(mode="json")]),
        _row("pricey", cats_allowed=True, units=[Unit(price=2500).model_dump(mode="json")]),
        _row("nopri", cats_allowed=True, units=[Unit().model_dump(mode="json")]),
    ]
    out = rank(_frame(rows), filt=FilterConfig(require_cats=True, price_max=1000))
    assert set(out["listing_id"]) == {"cheap", "nopri"}


def test_parse_weights_csv_round_trip() -> None:
    w = parse_weights_csv("rating=0.4,price=0.05,sentiment=0.2")
    assert w.rating == 0.4
    assert w.price == 0.05
    assert w.sentiment == 0.2
    # untouched fields keep defaults
    assert w.review_volume == Weights().review_volume


def test_parse_weights_csv_blank() -> None:
    w = parse_weights_csv(None)
    assert w == Weights()
