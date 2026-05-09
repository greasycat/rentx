from __future__ import annotations

CANONICAL: tuple[str, ...] = (
    "air_conditioning",
    "in_unit_laundry",
    "shared_laundry",
    "dishwasher",
    "pet_friendly",
    "parking",
    "garage",
    "pool",
    "gym",
    "balcony",
    "hardwood_floors",
    "furnished",
    "elevator",
    "doorman",
    "ev_charging",
)

_ALIASES: dict[str, str] = {
    "a/c": "air_conditioning",
    "ac": "air_conditioning",
    "central air": "air_conditioning",
    "washer/dryer in unit": "in_unit_laundry",
    "in-unit laundry": "in_unit_laundry",
    "in-unit washer & dryer": "in_unit_laundry",
    "laundry room": "shared_laundry",
    "on-site laundry": "shared_laundry",
    "pets allowed": "pet_friendly",
    "cats allowed": "pet_friendly",
    "dogs allowed": "pet_friendly",
    "off-street parking": "parking",
    "covered parking": "parking",
    "fitness center": "gym",
    "swimming pool": "pool",
    "wood floors": "hardwood_floors",
    "ev charger": "ev_charging",
}


def normalize(raw: str) -> str | None:
    if not raw:
        return None
    key = raw.strip().lower()
    if key in _ALIASES:
        return _ALIASES[key]
    if key in CANONICAL:
        return key
    snake = key.replace(" ", "_").replace("-", "_")
    return snake if snake in CANONICAL else None


def normalize_many(raws: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for r in raws:
        n = normalize(r)
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return out
