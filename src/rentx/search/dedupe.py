from __future__ import annotations

import math
import re
from collections.abc import Iterable

from rapidfuzz import fuzz

from rentx.common.models import Listing

_WS = re.compile(r"\s+")
_PUNCT = re.compile(r"[^\w\s]")
_ZIP_RE = re.compile(r"\b(\d{5})\b")
_STREET_NUM_RE = re.compile(r"^\s*(\d+)\b")

ADDR_THRESHOLD = 88
GEO_METERS = 50.0
GEO_FALLBACK_THRESHOLD = 70


def _normalize_address(addr: str) -> str:
    s = addr.lower()
    s = _PUNCT.sub(" ", s)
    s = _WS.sub(" ", s).strip()
    s = re.sub(r"\b(usa|united states)\b", "", s).strip()
    return s


def _zip_of(addr: str) -> str:
    """Bucket key. ZIP if present; otherwise an empty-bucket sentinel.

    Keeps fuzzy comparisons O(N²) only inside ~hundred-listing ZIP buckets.
    """
    m = _ZIP_RE.search(addr or "")
    return m.group(1) if m else ""


def _haversine_m(a: Listing, b: Listing) -> float | None:
    """Distance between two listings in meters; None if either lacks coords."""
    if (
        a.lat is None or a.lng is None
        or b.lat is None or b.lng is None
    ):
        return None
    R = 6_371_000.0
    p1 = math.radians(a.lat)
    p2 = math.radians(b.lat)
    dp = math.radians(b.lat - a.lat)
    dl = math.radians(b.lng - a.lng)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(math.sqrt(h))


def _is_richer(a: Listing, b: Listing) -> bool:
    """``a`` is richer than ``b`` (preserves the existing tiebreak rule)."""
    return (len(a.amenities), len(a.units)) > (len(b.amenities), len(b.units))


def _street_number(addr: str) -> str | None:
    m = _STREET_NUM_RE.search(addr.strip())
    return m.group(1) if m else None


def _same_listing(
    a: Listing,
    b: Listing,
    addr_threshold: int = ADDR_THRESHOLD,
    geo_meters: float = GEO_METERS,
    geo_fallback_threshold: int = GEO_FALLBACK_THRESHOLD,
) -> bool:
    """Two listings refer to the same property if all of:

    1. Street numbers match (or one is missing — buildings without one are
       rare; if both are missing we still allow the fuzzy compare).
    2. Either:
       - normalized addresses score ``>= addr_threshold`` on token_set_ratio, OR
       - they're within ``geo_meters`` AND clear ``geo_fallback_threshold``.

    Without (1), ``token_set_ratio`` collapses adjacent buildings on the same
    street ("100 A St, Tucson AZ" vs "200 B St, Tucson AZ") because most
    tokens overlap.
    """
    addr_a = a.address or ""
    addr_b = b.address or ""
    if not addr_a or not addr_b:
        return False

    num_a = _street_number(addr_a)
    num_b = _street_number(addr_b)
    if num_a and num_b and num_a != num_b:
        return False

    na = _normalize_address(addr_a)
    nb = _normalize_address(addr_b)
    score = fuzz.token_set_ratio(na, nb)
    if score >= addr_threshold:
        return True
    dist = _haversine_m(a, b)
    if dist is not None and dist <= geo_meters and score >= geo_fallback_threshold:
        return True
    return False


def dedupe(
    listings: Iterable[Listing],
    addr_threshold: int = ADDR_THRESHOLD,
    geo_meters: float = GEO_METERS,
) -> list[Listing]:
    """Collapse near-duplicate listings across sources.

    Pre-buckets by ZIP (when present) so fuzzy comparisons stay cheap, then
    pairwise-compares within bucket using ``_same_listing``. The richer
    record (more amenities, then more units) wins each merge.
    """
    bucket: dict[str, list[list[Listing]]] = {}
    for ll in listings:
        b = bucket.setdefault(_zip_of(ll.address or ""), [])
        placed = False
        for group in b:
            rep = group[0]
            if _same_listing(ll, rep, addr_threshold, geo_meters):
                group.append(ll)
                placed = True
                break
        if not placed:
            b.append([ll])

    out: list[Listing] = []
    for groups in bucket.values():
        for g in groups:
            best = g[0]
            for cand in g[1:]:
                if _is_richer(cand, best):
                    best = cand
            out.append(best)
    return out
