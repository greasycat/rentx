from __future__ import annotations

import json
from dataclasses import dataclass, replace
from urllib.parse import quote


@dataclass(slots=True)
class BBox:
    west: float
    south: float
    east: float
    north: float


@dataclass(slots=True)
class SearchQuery:
    region_slug: str  # e.g. "tucson-az"
    region_id: int | None = None
    region_type: int = 6  # Zillow: 6 = city
    bbox: BBox | None = None
    map_zoom: int = 12
    users_search_term: str | None = None
    price_min: int | None = None
    price_max: int | None = None
    beds_min: int | None = None
    require_air_conditioning: bool = False
    pets_allowed: bool = False
    page: int = 1


def _zillow_filter_state(q: SearchQuery) -> dict:
    fs: dict = {
        "fr": {"value": True},     # for rent
        "fsba": {"value": False},  # for sale by agent
        "fsbo": {"value": False},  # for sale by owner
        "nc": {"value": False},
        "cmsn": {"value": False},
        "auc": {"value": False},
        "fore": {"value": False},
        "sort": {"value": "featured"},
        "cat": {"value": True},
    }
    mp: dict = {}
    if q.price_min is not None:
        mp["min"] = q.price_min
    if q.price_max is not None:
        mp["max"] = q.price_max
    if mp:
        fs["mp"] = mp
    if q.beds_min is not None:
        fs["beds"] = {"min": q.beds_min}
    if q.require_air_conditioning:
        fs["ac"] = {"value": True}
    if q.pets_allowed:
        fs["pets"] = {"value": 1}
    return fs


def zillow_search_url(q: SearchQuery) -> str:
    state: dict = {
        "isMapVisible": True,
        "isListVisible": True,
        "filterState": _zillow_filter_state(q),
        "mapZoom": q.map_zoom,
        "pagination": {"currentPage": q.page} if q.page > 1 else {},
    }
    if q.bbox:
        state["mapBounds"] = {
            "west": q.bbox.west,
            "east": q.bbox.east,
            "south": q.bbox.south,
            "north": q.bbox.north,
        }
    if q.region_id is not None:
        state["regionSelection"] = [
            {"regionId": q.region_id, "regionType": q.region_type}
        ]
    if q.users_search_term:
        state["usersSearchTerm"] = q.users_search_term

    encoded = quote(json.dumps(state, separators=(",", ":")), safe="")
    return f"https://www.zillow.com/{q.region_slug}/rentals/?searchQueryState={encoded}"


def next_page(q: SearchQuery) -> SearchQuery:
    return replace(q, page=q.page + 1)


def apartmentscom_search_url(q: SearchQuery) -> str:
    """Build a slug-based apartments.com URL.

    URL pattern: ``apartments.com/<region_slug>/<filter-slugs>/<page>/``.
    Filter slugs are stitched together (e.g. ``under-1300``,
    ``min-2-bedrooms``) — apartments.com expects one path segment per filter.
    """
    base = f"https://www.apartments.com/{q.region_slug.strip('/')}/"
    filters: list[str] = []
    if q.price_max is not None:
        filters.append(f"under-{q.price_max}")
    if q.price_min is not None:
        filters.append(f"min-{q.price_min}")
    if q.beds_min is not None and q.beds_min > 0:
        filters.append(f"min-{q.beds_min}-bedrooms")
    if q.pets_allowed:
        filters.append("pet-friendly")
    if q.require_air_conditioning:
        filters.append("air-conditioning")
    if filters:
        base += "/".join(filters) + "/"
    if q.page > 1:
        base += f"{q.page}/"
    return base


