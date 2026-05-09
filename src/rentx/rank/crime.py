"""Crime-safety scoring sourced from NeighborhoodScout.

Their map iframe renders each Tucson neighborhood as a polygon plus a small
properties bag (``c, d, r, o, s``). Empirically:

  - ``c`` is a decile (0-9). Higher = safer.
    (Saddlebrooke=9, Barrio Hollywood=1 etc. confirms direction.)

We download the city's bundled-features JSON once via Playwright (the
endpoint is gated by Akamai/CloudFront and rejects bare curl), cache it,
then use a point-in-polygon test to map each listing's lat/lng to its
neighborhood's ``c`` value.

Public surface:
  - ``fetch_features(settings, city_id, force) -> list[dict]``
    Returns parsed GeoJSON-like neighborhood features. Cached on disk.
  - ``crime_safety(lat, lng, features) -> int | None``
    Returns the matching neighborhood's ``c`` (0-9) or ``None`` when
    outside any polygon.
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

from rentx.common.browser import browser_context
from rentx.common.config import Settings
from rentx.common.logging_setup import log

# Tucson city ID on NeighborhoodScout (observed in their map iframe).
TUCSON_CITY_ID = 628

# Bundled features endpoint matched by URL substring.
_BUNDLED_RE = re.compile(r"/polygons/bundled_features/cities/(\d+)\.json")


def cache_path(settings: Settings, city_id: int) -> Path:
    return (
        settings.raw_dir
        / "neighborhoodscout"
        / f"city_{city_id}_features.json"
    )


async def fetch_features(
    settings: Settings,
    city_id: int = TUCSON_CITY_ID,
    *,
    force: bool = False,
) -> list[dict[str, Any]]:
    """Load NeighborhoodScout's bundled features for ``city_id``.

    Cached on disk indefinitely (the data is roughly static; re-fetch with
    ``force=True`` if you want a refresh). Returns the list of parsed
    feature dicts.
    """
    cp = cache_path(settings, city_id)
    if cp.exists() and not force:
        try:
            return json.loads(cp.read_text())
        except json.JSONDecodeError:
            log.warning("nbs.cache_corrupt", path=str(cp))

    log.info("nbs.fetch_start", city_id=city_id)
    raw = await _fetch_via_browser(settings, city_id)
    if raw is None:
        raise RuntimeError(
            f"failed to capture NeighborhoodScout bundled_features for city {city_id}"
        )

    # Their endpoint returns a JSON list of *strings*, each string itself a
    # JSON-encoded feature. Decode to a list of dicts here so callers don't
    # have to care.
    decoded: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, dict):
            decoded.append(item)
            continue
        if not isinstance(item, str):
            continue
        try:
            decoded.append(json.loads(item))
        except json.JSONDecodeError:
            continue

    cp.parent.mkdir(parents=True, exist_ok=True)
    cp.write_text(json.dumps(decoded), encoding="utf-8")
    log.info("nbs.fetch_done", features=len(decoded), path=str(cp))
    return decoded


async def _fetch_via_browser(
    settings: Settings, city_id: int
) -> list[Any] | None:
    """Drive Playwright to load the crime page; intercept the JSON XHR."""
    settings.ensure_dirs()
    captured: dict[str, Any] = {}

    async with browser_context(settings, "neighborhoodscout") as ctx:
        page = await ctx.new_page()
        page.set_default_timeout(20_000)
        page.set_default_navigation_timeout(30_000)

        async def on_response(resp):  # noqa: ANN001
            m = _BUNDLED_RE.search(resp.url)
            if not m:
                return
            if int(m.group(1)) != city_id:
                return
            if not resp.ok:
                return
            try:
                captured["body"] = await resp.text()
                captured["url"] = resp.url
            except Exception as e:  # noqa: BLE001
                log.warning("nbs.body_read_failed", err=str(e))

        page.on("response", on_response)
        url = "https://www.neighborhoodscout.com/az/tucson/crime"
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=30_000)
        except Exception as e:  # noqa: BLE001
            log.warning("nbs.goto_err", err=str(e))
        try:
            await page.wait_for_load_state("networkidle", timeout=8_000)
        except Exception:  # noqa: BLE001
            pass
        # The iframe loads features lazily as the map mounts; give it 3s.
        await asyncio.sleep(3)
        await page.close()

    if "body" not in captured:
        return None
    try:
        return json.loads(captured["body"])
    except json.JSONDecodeError:
        log.warning("nbs.bad_body_json")
        return None


# ---- point-in-polygon -----------------------------------------------------

def _point_in_ring(lng: float, lat: float, ring: list[list[float]]) -> bool:
    """Standard ray-casting test for a single linear ring.

    GeoJSON rings are ``[[lng, lat], ...]``; we treat them in (x=lng, y=lat).
    """
    inside = False
    n = len(ring)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if ((yi > lat) != (yj > lat)) and (
            lng < (xj - xi) * (lat - yi) / (yj - yi + 1e-18) + xi
        ):
            inside = not inside
        j = i
    return inside


def _bbox_contains(bbox: Any, lng: float, lat: float) -> bool:
    """``bbox`` from NeighborhoodScout is ``[[w,s], [e,n]]``."""
    if not isinstance(bbox, list) or len(bbox) < 2:
        return True  # missing bbox: don't pre-filter
    sw, ne = bbox[0], bbox[1]
    return sw[0] <= lng <= ne[0] and sw[1] <= lat <= ne[1]


def _point_in_feature(feature: dict[str, Any], lng: float, lat: float) -> bool:
    geom = feature.get("geometry") or {}
    if not _bbox_contains(geom.get("bbox"), lng, lat):
        return False
    if geom.get("type") != "MultiPolygon":
        return False
    for polygon in geom.get("coordinates") or []:
        if not polygon:
            continue
        outer = polygon[0]
        if not _point_in_ring(lng, lat, outer):
            continue
        # Subtract any hole rings.
        in_hole = False
        for hole in polygon[1:]:
            if _point_in_ring(lng, lat, hole):
                in_hole = True
                break
        if not in_hole:
            return True
    return False


def crime_safety(
    lat: float | None,
    lng: float | None,
    features: list[dict[str, Any]],
) -> int | None:
    """Return the ``c`` decile (0-9) of the neighborhood containing
    ``(lat, lng)``. ``None`` when either coord is missing or no polygon
    contains the point."""
    if lat is None or lng is None:
        return None
    for feature in features:
        if not _point_in_feature(feature, lng, lat):
            continue
        c = (feature.get("properties") or {}).get("c")
        if isinstance(c, int):
            return c
    return None


def feature_summary(features: list[dict[str, Any]]) -> str:
    """One-line digest, useful for logs / smoke tests."""
    cs = [
        (p or {}).get("c")
        for f in features
        if isinstance(p := f.get("properties"), dict)
    ]
    cs = [c for c in cs if isinstance(c, int)]
    if not cs:
        return f"{len(features)} features (no c values)"
    return (
        f"{len(features)} features, c range {min(cs)}-{max(cs)}, "
        f"mean {sum(cs)/len(cs):.1f}"
    )
