from __future__ import annotations

import json
from pathlib import Path

import pytest

from rentx.common.config import Settings
from rentx.rank.crime import (
    _bbox_contains,
    _point_in_feature,
    _point_in_ring,
    cache_path,
    crime_safety,
    feature_summary,
)


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path)


# A small square around Tucson centroid for unit-testing the geometry helpers.
SQUARE = [
    [-110.99, 32.20],
    [-110.95, 32.20],
    [-110.95, 32.24],
    [-110.99, 32.24],
    [-110.99, 32.20],
]


def _feature(name: str, c: int, ring=SQUARE) -> dict:
    xs = [pt[0] for pt in ring]
    ys = [pt[1] for pt in ring]
    return {
        "geometry": {
            "type": "MultiPolygon",
            "coordinates": [[ring]],
            "bbox": [[min(xs), min(ys)], [max(xs), max(ys)]],
        },
        "properties": {"name": name, "c": c},
    }


def test_point_in_ring_inside_outside() -> None:
    assert _point_in_ring(-110.97, 32.22, SQUARE)
    assert not _point_in_ring(-111.10, 32.22, SQUARE)
    assert not _point_in_ring(-110.97, 32.10, SQUARE)


def test_bbox_contains() -> None:
    bbox = [[-111.00, 32.10], [-110.90, 32.30]]
    assert _bbox_contains(bbox, -110.95, 32.20)
    assert not _bbox_contains(bbox, -110.50, 32.20)


def test_point_in_feature_with_multipolygon() -> None:
    f = _feature("Test", c=7)
    assert _point_in_feature(f, lng=-110.97, lat=32.22)
    assert not _point_in_feature(f, lng=-111.10, lat=32.22)


def test_crime_safety_returns_c_value() -> None:
    f1 = _feature("Hot", c=1, ring=[
        [-111.10, 32.20], [-111.05, 32.20], [-111.05, 32.24],
        [-111.10, 32.24], [-111.10, 32.20]
    ])
    f2 = _feature("Safe", c=9)  # the SQUARE region
    features = [f1, f2]
    assert crime_safety(32.22, -110.97, features) == 9
    assert crime_safety(32.22, -111.07, features) == 1


def test_crime_safety_returns_none_outside() -> None:
    features = [_feature("Test", c=5)]
    # Way out of bounds:
    assert crime_safety(33.0, -109.0, features) is None
    # Missing coords:
    assert crime_safety(None, None, features) is None
    assert crime_safety(32.22, None, features) is None


def test_crime_safety_skips_holes() -> None:
    """A point inside a hole should NOT be considered inside the polygon."""
    outer = [
        [-110.99, 32.20], [-110.93, 32.20],
        [-110.93, 32.26], [-110.99, 32.26],
        [-110.99, 32.20],
    ]
    hole = [
        [-110.97, 32.22], [-110.95, 32.22],
        [-110.95, 32.24], [-110.97, 32.24],
        [-110.97, 32.22],
    ]
    feature = {
        "geometry": {
            "type": "MultiPolygon",
            "coordinates": [[outer, hole]],
            "bbox": [[-110.99, 32.20], [-110.93, 32.26]],
        },
        "properties": {"c": 5},
    }
    # In the outer ring, outside the hole:
    assert crime_safety(32.21, -110.94, [feature]) == 5
    # Inside the hole:
    assert crime_safety(32.23, -110.96, [feature]) is None


def test_cache_path_uses_settings_raw_dir(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    p = cache_path(s, 628)
    assert p == tmp_path / "raw" / "neighborhoodscout" / "city_628_features.json"


def test_feature_summary_renders(tmp_path: Path) -> None:
    feats = [_feature("a", c=2), _feature("b", c=8), _feature("c", c=5)]
    out = feature_summary(feats)
    assert "3 features" in out
    assert "c range 2-8" in out


@pytest.mark.asyncio
async def test_fetch_features_uses_disk_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the cache file exists, ``fetch_features`` must NOT touch the network."""
    from rentx.rank import crime as crime_mod

    async def boom(*args, **kwargs):
        raise AssertionError("network not allowed when cached")

    monkeypatch.setattr(crime_mod, "_fetch_via_browser", boom)

    s = _settings(tmp_path)
    s.ensure_dirs()
    cp = cache_path(s, 628)
    cp.parent.mkdir(parents=True, exist_ok=True)
    cp.write_text(json.dumps([_feature("cached", c=3)]))

    out = await crime_mod.fetch_features(s, 628)
    assert len(out) == 1
    assert out[0]["properties"]["c"] == 3


@pytest.mark.asyncio
async def test_fetch_features_force_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``force=True`` re-fetches even when the cache exists."""
    from rentx.rank import crime as crime_mod

    s = _settings(tmp_path)
    s.ensure_dirs()
    cp = cache_path(s, 628)
    cp.parent.mkdir(parents=True, exist_ok=True)
    cp.write_text(json.dumps([_feature("stale", c=1)]))

    fresh = [json.dumps(_feature("fresh", c=9))]

    async def fake(_settings, _cid):
        return fresh

    monkeypatch.setattr(crime_mod, "_fetch_via_browser", fake)
    out = await crime_mod.fetch_features(s, 628, force=True)
    assert len(out) == 1
    assert out[0]["properties"]["c"] == 9
    # Cache file rewritten:
    assert json.loads(cp.read_text())[0]["properties"]["c"] == 9
