"""Google Places review enrichment.

Two-step lookup:
  1. **Find Place from Text** — match by ``"<name>, <address>"``; returns a
     ``place_id`` plus geometry we can use to confirm proximity.
  2. **Place Details** — given the ``place_id``, fetch ``rating``,
     ``user_ratings_total``, and up to 5 ``reviews``.

Both responses are cached on disk because each call costs money. Cache keys:
  - find-place: sha1(``name|address``).
  - details: ``place_id``.

We also write a per-listing aggregate marker so callers can tell which
listings have already been processed against gmaps even when no place was
found.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rentx.common.config import Settings
from rentx.common.ids import review_id
from rentx.common.logging_setup import log
from rentx.common.models import Listing, Review
from rentx.review.normalize import parse_date

NAME = "gmaps"

_FIND_PLACE_URL = "https://maps.googleapis.com/maps/api/place/findplacefromtext/json"
_DETAILS_URL = "https://maps.googleapis.com/maps/api/place/details/json"

# Match accepted as "this is the right building" if either:
#   - geo distance <= GEO_HIT_M  (strict, for buildings with coords)
#   - or fuzzy address match (no geo on the listing)
GEO_HIT_M = 200.0  # apartments + Google's geo can disagree by a block or so


def _sha1(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8")).hexdigest()


def _haversine_m(
    lat1: float, lng1: float, lat2: float, lng2: float
) -> float:
    R = 6_371_000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.asin(math.sqrt(h))


class GMapsClient:
    """Tiny urllib-based client with disk cache. Sync HTTP — both endpoints
    are sequential per listing anyway, and avoiding an httpx dep keeps the
    cache layer simple to test."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        api_key = settings.google_place_api
        if not api_key:
            raise RuntimeError(
                "GOOGLE_PLACE_API not set. Add it to .env to enable the "
                "gmaps review source."
            )
        self._api_key = api_key
        self.find_dir = settings.raw_dir / NAME / "findplace"
        self.details_dir = settings.raw_dir / NAME / "details"
        self.find_dir.mkdir(parents=True, exist_ok=True)
        self.details_dir.mkdir(parents=True, exist_ok=True)
        # Coarse rate-limit floor. Free tier still rate-limits per-second,
        # and we don't gain anything by hammering.
        self._min_request_interval_s = 0.05
        self._last_request_at = 0.0

    def _http_get(self, url: str, params: dict[str, str]) -> dict[str, Any]:
        now = time.monotonic()
        delay = self._min_request_interval_s - (now - self._last_request_at)
        if delay > 0:
            time.sleep(delay)
        full = url + "?" + urllib.parse.urlencode(params)
        with urllib.request.urlopen(full, timeout=15) as resp:  # noqa: S310
            body = resp.read()
        self._last_request_at = time.monotonic()
        return json.loads(body)

    # ----- find-place ---------------------------------------------------

    def _find_cache_path(self, query: str) -> Path:
        return self.find_dir / f"{_sha1(query)}.json"

    def find_place(self, name: str, address: str) -> dict[str, Any] | None:
        """Resolve ``"<name>, <address>"`` to a Place. Cached on disk.

        Returns the candidate dict (with ``place_id``, ``geometry``,
        ``formatted_address``, ``name``) or ``None`` if no match.
        """
        query = f"{(name or '').strip()}, {(address or '').strip()}".strip(", ")
        if not query:
            return None
        cache_path = self._find_cache_path(query)
        if cache_path.exists():
            try:
                cached = json.loads(cache_path.read_text())
                return cached.get("candidate")
            except (json.JSONDecodeError, OSError):
                pass

        params = {
            "input": query,
            "inputtype": "textquery",
            "fields": "place_id,name,formatted_address,geometry",
            "key": self._api_key,
        }
        log.info("gmaps.find_place", query=query[:120])
        try:
            data = self._http_get(_FIND_PLACE_URL, params)
        except Exception as e:  # noqa: BLE001
            log.warning("gmaps.find_place_err", err=str(e), query=query[:120])
            return None

        candidates = data.get("candidates") or []
        candidate = candidates[0] if candidates else None
        # Cache both hits and misses so we don't re-charge on retries.
        try:
            cache_path.write_text(
                json.dumps({"query": query, "raw": data, "candidate": candidate})
            )
        except OSError as e:
            log.warning("gmaps.find_cache_write_failed", err=str(e))
        log.info(
            "gmaps.find_place_done",
            status=data.get("status"),
            hit=bool(candidate),
            place_id=(candidate or {}).get("place_id"),
        )
        return candidate

    # ----- place-details ------------------------------------------------

    SORT_MODES = ("most_relevant", "newest")

    def _details_cache_path(self, place_id: str, sort: str) -> Path:
        # place_id can contain non-fs-safe chars; sha1 it. Sort goes into
        # the key so the two sort modes never collide.
        suffix = "" if sort == "most_relevant" else f"_{sort}"
        return self.details_dir / f"{_sha1(place_id)}{suffix}.json"

    def place_details(
        self, place_id: str, sort: str = "most_relevant"
    ) -> dict[str, Any] | None:
        """Fetch ``rating``, ``user_ratings_total``, and up to 5 reviews.

        ``sort`` accepts ``most_relevant`` (default) or ``newest``. Cached
        per (place_id, sort) so calling both sorts costs two API hits, then
        zero on re-runs.
        """
        if not place_id:
            return None
        if sort not in self.SORT_MODES:
            raise ValueError(f"unknown sort {sort!r}; expected one of {self.SORT_MODES}")
        cache_path = self._details_cache_path(place_id, sort)
        if cache_path.exists():
            try:
                cached = json.loads(cache_path.read_text())
                return cached.get("result")
            except (json.JSONDecodeError, OSError):
                pass

        params = {
            "place_id": place_id,
            "fields": "name,rating,user_ratings_total,reviews,formatted_address,geometry",
            "reviews_sort": sort,
            "key": self._api_key,
        }
        log.info("gmaps.details", place_id=place_id, sort=sort)
        try:
            data = self._http_get(_DETAILS_URL, params)
        except Exception as e:  # noqa: BLE001
            log.warning("gmaps.details_err", err=str(e), place_id=place_id)
            return None
        result = data.get("result")
        try:
            cache_path.write_text(
                json.dumps(
                    {"place_id": place_id, "sort": sort, "raw": data, "result": result}
                )
            )
        except OSError as e:
            log.warning("gmaps.details_cache_write_failed", err=str(e))
        log.info(
            "gmaps.details_done",
            status=data.get("status"),
            sort=sort,
            reviews=len((result or {}).get("reviews") or []),
        )
        return result

    def collect_reviews(self, place_id: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """Fetch ``most_relevant`` + ``newest`` and return (one details
        result, deduped reviews).

        Doubles the review pool from ~5 to ~10 per place. Dedup key is
        the review's ``time`` + first 80 chars of ``text`` — the same
        review may appear in both sort orders.
        """
        result_relevant = self.place_details(place_id, "most_relevant")
        result_newest = self.place_details(place_id, "newest")
        # Pick whichever returned data for aggregate fields. If both did,
        # most_relevant wins (its `rating`/`user_ratings_total` is computed
        # over the full review pool — same as newest, but be explicit).
        details = result_relevant or result_newest
        seen: set[tuple[Any, str]] = set()
        merged: list[dict[str, Any]] = []
        for src in (result_relevant, result_newest):
            for r in (src or {}).get("reviews") or []:
                if not isinstance(r, dict):
                    continue
                key = (r.get("time"), (r.get("text") or "")[:80])
                if key in seen:
                    continue
                seen.add(key)
                merged.append(r)
        return details, merged


def _candidate_matches_listing(
    candidate: dict[str, Any], listing: Listing
) -> bool:
    """Confirm that a Find-Place hit really refers to the listing.

    If we have lat/lng on both sides, require they're within ``GEO_HIT_M``.
    Otherwise accept the hit blindly — the caller can decide to gate
    further if they want.
    """
    if listing.lat is None or listing.lng is None:
        return True
    geo = candidate.get("geometry") or {}
    loc = geo.get("location") if isinstance(geo, dict) else None
    if not isinstance(loc, dict):
        return True
    try:
        lat = float(loc["lat"])
        lng = float(loc["lng"])
    except (KeyError, TypeError, ValueError):
        return True
    dist = _haversine_m(listing.lat, listing.lng, lat, lng)
    return dist <= GEO_HIT_M


def _reviews_from_details(
    details: dict[str, Any], listing_id_: str
) -> list[Review]:
    out: list[Review] = []
    for r in (details.get("reviews") or []):
        if not isinstance(r, dict):
            continue
        text = r.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        ts = r.get("time")
        date = (
            datetime.fromtimestamp(ts, tz=timezone.utc) if isinstance(ts, (int, float))
            else parse_date(r.get("relative_time_description"))
        )
        rating = r.get("rating")
        try:
            rating_int = int(rating) if rating is not None else None
        except (TypeError, ValueError):
            rating_int = None
        out.append(
            Review(
                review_id=review_id(listing_id_, text),
                listing_id=listing_id_,
                source=NAME,
                text=text.strip(),
                rating=rating_int,
                date=date,
                author_handle=r.get("author_name"),
            )
        )
    return out


def _aggregate_from_details(
    details: dict[str, Any],
) -> tuple[float | None, int | None]:
    rating = details.get("rating")
    count = details.get("user_ratings_total")
    rating_f: float | None = None
    if rating is not None:
        try:
            rating_f = float(rating)
        except (TypeError, ValueError):
            rating_f = None
    count_i: int | None = None
    if count is not None:
        try:
            count_i = int(count)
        except (TypeError, ValueError):
            count_i = None
    return rating_f, count_i


class GMapsReviewSource:
    """Pull aggregate rating + recent reviews from Google Places.

    Designed as a *secondary* enrichment pass — runs after a primary source
    (zillow / apartmentscom). Per-listing API calls cost money, so all
    responses are cached to disk and re-runs hit the cache.
    """

    name = NAME

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.client = GMapsClient(settings)

    async def iter_enrich(
        self,
        listings: list[Listing],
        limit: int | None = None,
        save_photos: bool = False,  # gmaps doesn't ship photos here
        photos_max: int = 0,
    ):
        del save_photos, photos_max  # parity with other sources
        target = listings if limit is None else listings[:limit]
        for i, listing in enumerate(target, 1):
            enriched, reviews = await asyncio.to_thread(
                self._enrich_one, listing, i, len(target)
            )
            yield enriched, reviews

    def _enrich_one(
        self, listing: Listing, i: int, total: int
    ) -> tuple[Listing, list[Review]]:
        log.info(
            "gmaps.enrich",
            i=i,
            of=total,
            id=listing.listing_id[:12],
            name=(listing.name or "")[:60],
        )
        candidate = self.client.find_place(listing.name or "", listing.address)
        if not candidate:
            return self._mark_processed(listing), []
        if not _candidate_matches_listing(candidate, listing):
            log.info(
                "gmaps.match_rejected",
                id=listing.listing_id[:12],
                place_id=candidate.get("place_id"),
            )
            return self._mark_processed(listing), []

        details, raw_reviews = self.client.collect_reviews(
            candidate.get("place_id") or ""
        )
        if not details:
            return self._mark_processed(listing), []

        gmaps_rating, gmaps_count = _aggregate_from_details(details)
        # Wrap merged review list back into a details-shaped dict so the
        # existing builder reuses the same code path.
        reviews = _reviews_from_details(
            {**details, "reviews": raw_reviews}, listing.listing_id
        )

        # Don't overwrite a primary-source avg_rating; only fill in when the
        # listing has none. Same for review_count.
        update: dict[str, Any] = {"enriched_at": datetime.now(timezone.utc)}
        if listing.avg_rating is None and gmaps_rating is not None:
            update["avg_rating"] = gmaps_rating
        if (listing.review_count is None or listing.review_count == 0) and gmaps_count:
            update["review_count"] = gmaps_count

        return listing.model_copy(update=update), reviews

    def _mark_processed(self, listing: Listing) -> Listing:
        """Stamp ``enriched_at`` even when no place / reviews were found
        so the skip filter can ignore this listing on re-runs."""
        if listing.enriched_at is not None:
            return listing
        return listing.model_copy(
            update={"enriched_at": datetime.now(timezone.utc)}
        )
