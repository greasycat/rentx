"""Predefined weight profiles for ``rentx rank --multi``.

Each profile is a complete ``Weights`` value. Profiles share the same hard
filter (cat-friendly), so all listings appear in every profile's output —
only the relative ordering changes.
"""
from __future__ import annotations

from rentx.rank.rank import Weights

PROFILES: dict[str, Weights] = {
    "balanced": Weights(
        rating=0.30,
        sentiment=0.20,
        review_volume=0.15,
        price=0.05,
        photos=0.05,
        crime_safety=0.20,
        negative_penalty=0.10,
    ),
    # Lean hard on review-derived signals; price + photos almost ignored.
    "quality": Weights(
        rating=0.40,
        sentiment=0.30,
        review_volume=0.15,
        price=0.05,
        photos=0.00,
        crime_safety=0.10,
        negative_penalty=0.10,
    ),
    # Cheap matters more than anything else.
    "budget": Weights(
        rating=0.15,
        sentiment=0.10,
        review_volume=0.10,
        price=0.45,
        photos=0.05,
        crime_safety=0.15,
        negative_penalty=0.05,
    ),
    # Safety dominates; quality used as a tiebreak.
    "safety": Weights(
        rating=0.20,
        sentiment=0.10,
        review_volume=0.10,
        price=0.05,
        photos=0.05,
        crime_safety=0.50,
        negative_penalty=0.10,
    ),
}


def list_profile_names() -> list[str]:
    return list(PROFILES.keys())
