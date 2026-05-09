from __future__ import annotations

from rentx.review.topics import tag


def test_topic_tagging_examples() -> None:
    cases = [
        ("Walls are paper-thin, neighbors are loud all night.", {"noise"}),
        ("Maintenance never came to fix the leak.", {"maintenance"}),
        ("Saw cockroaches in the kitchen and ants in the bathroom.", {"roaches"}),
        ("Parking is a nightmare, my car got towed twice.", {"parking"}),
        (
            "The leasing office staff are rude and unresponsive.",
            {"staff"},
        ),
        ("Way too expensive for what you get, not worth the rent.", {"value"}),
    ]
    for text, expected in cases:
        got = set(tag(text))
        assert expected.issubset(got), f"missed {expected - got} in {text!r}"


def test_topic_no_match() -> None:
    assert tag("The sky is blue.") == []


def test_topic_empty() -> None:
    assert tag("") == []
