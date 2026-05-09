"""Composite ranking over enriched listings.

Hard filter: must allow cats. Per user heuristic:
  - explicit ``cats_allowed=True`` passes;
  - ``dogs_allowed=True`` (assumed to also imply cats);
  - ``pet_friendly`` amenity tag (when no explicit policy);
  - unknown pet info also passes (recall-leaning), with a flag in output;
  - explicit ``cats_allowed=False`` and ``dogs_allowed=False`` rejects.

Soft scoring weights (default, quality-first):
  +0.35 normalize(avg_rating, 0..5)
  +0.25 sentiment_mean (already -1..1, clamped to 0..1)
  +0.15 log_normalize(review_count)
  +0.10 (1 - normalize(min_price))
  +0.10 normalize(photo_count, cap=20)
  -0.10 has_negative_topic in {roaches, noise, maintenance}

Listings missing a signal use the cohort median for that signal so absence
doesn't dominate either way. Range of final score is roughly -0.10 .. 1.05.
"""
from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from rentx.common.logging_setup import log

NEGATIVE_TOPICS = ("roaches", "noise", "maintenance")


@dataclass(slots=True)
class Weights:
    rating: float = 0.30
    sentiment: float = 0.20
    review_volume: float = 0.15
    price: float = 0.05
    photos: float = 0.05
    crime_safety: float = 0.20
    negative_penalty: float = 0.10


@dataclass(slots=True)
class FilterConfig:
    require_cats: bool = True
    include_unknown_pets: bool = True
    bed_min: int | None = None
    bed_max: int | None = None
    price_max: int | None = None


def _is_iterable(v: Any) -> bool:
    return v is not None and hasattr(v, "__iter__") and not isinstance(v, str)


def _has_amenity(amenities: Any, name: str) -> bool:
    if not _is_iterable(amenities):
        return False
    try:
        return name in [str(a) for a in amenities]
    except Exception:  # noqa: BLE001
        return False


def _cat_class(row: pd.Series) -> str:
    """Classify a row's cat-allowance state.

    States used downstream:
      - ``cats``: explicit ``cats_allowed=True``
      - ``dogs_implies_cats``: ``dogs_allowed=True`` and cats not explicitly false
      - ``amenity_only``: pet_friendly amenity, no explicit policy
      - ``unknown``: no info at all
      - ``no_pets``: explicitly disallowed
    """
    cats = row.get("cats_allowed")
    dogs = row.get("dogs_allowed")
    amenity = _has_amenity(row.get("amenities"), "pet_friendly")
    if cats is True:
        return "cats"
    # User heuristic: dogs allowed implies cats allowed too — even when
    # cats_allowed is explicitly False, treat the dogs signal as overriding.
    if dogs is True:
        return "dogs_implies_cats"
    if amenity and cats is None and dogs is None:
        return "amenity_only"
    if cats is False and dogs is False:
        return "no_pets"
    return "unknown"


def _has_negative_topic(top_topics: Any) -> bool:
    if not _is_iterable(top_topics):
        return False
    try:
        s = {str(t) for t in top_topics}
    except Exception:  # noqa: BLE001
        return False
    return any(t in s for t in NEGATIVE_TOPICS)


def _min_unit_price(units: Any) -> float | None:
    if not _is_iterable(units):
        return None
    prices: list[int] = []
    for u in units:
        if not isinstance(u, dict):
            continue
        p = u.get("price")
        if isinstance(p, (int, float)) and p > 0:
            prices.append(int(p))
    return float(min(prices)) if prices else None


def _bed_range(units: Any) -> tuple[int | None, int | None]:
    if not _is_iterable(units):
        return None, None
    beds: list[int] = []
    for u in units:
        if not isinstance(u, dict):
            continue
        b = u.get("bed")
        if isinstance(b, (int, float)):
            beds.append(int(b))
    if not beds:
        return None, None
    return min(beds), max(beds)


def _normalize(values: pd.Series, lo: float | None = None, hi: float | None = None) -> pd.Series:
    """Linear scale to [0, 1] using either provided bounds or the data range."""
    if lo is None:
        lo = values.min(skipna=True)
    if hi is None:
        hi = values.max(skipna=True)
    if pd.isna(lo) or pd.isna(hi) or hi <= lo:
        return values * 0
    return (values.clip(lower=lo, upper=hi) - lo) / (hi - lo)


def _log_normalize(values: pd.Series) -> pd.Series:
    """log1p, then linear normalize. ``review_count=0`` → 0; ``=200`` ≈ 1."""
    logged = values.fillna(0).clip(lower=0).apply(lambda x: math.log1p(x))
    return _normalize(logged)


def _impute_median(s: pd.Series) -> pd.Series:
    """Fill missing with cohort median so absence is neutral."""
    if s.notna().any():
        return s.fillna(s.median())
    return s.fillna(0)


def _sentiment_to_unit(s: pd.Series) -> pd.Series:
    """Map VADER compound (-1..1) to (0..1)."""
    return ((s + 1) / 2).clip(lower=0, upper=1)


def filter_for_cats(
    df: pd.DataFrame, include_unknown: bool = True
) -> pd.DataFrame:
    df = df.copy()
    df["cat_class"] = df.apply(_cat_class, axis=1)
    keep = {"cats", "dogs_implies_cats", "amenity_only"}
    if include_unknown:
        keep.add("unknown")
    return df[df["cat_class"].isin(keep)].copy()


def attach_crime(
    df: pd.DataFrame,
    features: list[dict[str, Any]] | None,
) -> pd.DataFrame:
    """Add a ``crime_safety`` column (decile 0-9, None if not in any polygon)."""
    if not features:
        df = df.copy()
        df["crime_safety"] = None
        return df
    from rentx.rank.crime import crime_safety as _cs

    df = df.copy()
    df["crime_safety"] = df.apply(
        lambda r: _cs(r.get("lat"), r.get("lng"), features), axis=1
    )
    return df


def rank(
    df: pd.DataFrame,
    weights: Weights | None = None,
    filt: FilterConfig | None = None,
) -> pd.DataFrame:
    """Apply hard filter then composite scoring. Returns rows sorted by score desc.

    The returned frame keeps the input columns and adds:
      ``cat_class``, ``min_price``, ``min_bed``, ``max_bed``,
      ``has_negative_topic``, ``score``, ``rank``.
    """
    weights = weights or Weights()
    filt = filt or FilterConfig()

    df = df.copy()
    df["min_price"] = df["units"].apply(_min_unit_price)
    df[["min_bed", "max_bed"]] = df["units"].apply(
        lambda u: pd.Series(_bed_range(u))
    )
    df["has_negative_topic"] = df["top_topics"].apply(_has_negative_topic)

    if filt.require_cats:
        df = filter_for_cats(df, include_unknown=filt.include_unknown_pets)
    if filt.bed_min is not None:
        df = df[df["max_bed"].fillna(99) >= filt.bed_min]
    if filt.bed_max is not None:
        df = df[df["min_bed"].fillna(-1) <= filt.bed_max]
    if filt.price_max is not None:
        # Listings without a price still pass (we don't know).
        df = df[df["min_price"].isna() | (df["min_price"] <= filt.price_max)]

    if df.empty:
        df["score"] = pd.Series(dtype="float64")
        df["rank"] = pd.Series(dtype="int64")
        return df

    n_rating = _normalize(_impute_median(df["avg_rating"]), lo=1.0, hi=5.0)
    n_sentiment = _sentiment_to_unit(_impute_median(df["sentiment_mean"]))
    n_volume = _log_normalize(df["review_count"])
    # Higher price = lower contribution. Clip to a realistic rental band
    # before normalizing so the occasional sale-price outlier ($55k+, leaked
    # from Zillow's "for sale" listings) doesn't compress everyone else into
    # an indistinguishable lump near 1.0.
    price = _impute_median(df["min_price"]).clip(lower=400, upper=5000)
    n_price = 1.0 - _normalize(price, lo=400.0, hi=5000.0)
    n_photos = _normalize(_impute_median(df["photo_count"]), lo=0, hi=20)
    if "crime_safety" in df.columns:
        # NeighborhoodScout decile already (0-9); normalize to 0..1.
        crime = pd.to_numeric(df["crime_safety"], errors="coerce")
        n_crime = _normalize(_impute_median(crime), lo=0.0, hi=9.0)
    else:
        n_crime = pd.Series(0.5, index=df.index)
    neg_pen = df["has_negative_topic"].astype(int)

    score = (
        weights.rating * n_rating
        + weights.sentiment * n_sentiment
        + weights.review_volume * n_volume
        + weights.price * n_price
        + weights.photos * n_photos
        + weights.crime_safety * n_crime
        - weights.negative_penalty * neg_pen
    )

    df["score"] = score
    df = df.sort_values("score", ascending=False).reset_index(drop=True)
    df["rank"] = df.index + 1
    return df


def score_multi(
    df: pd.DataFrame,
    profiles: dict[str, Weights],
    filt: FilterConfig | None = None,
) -> pd.DataFrame:
    """Score each profile against the same filtered listing set.

    Returns one row per *kept* listing, with columns ``listing_id``, the
    pre-computed per-listing helpers (``min_price``, ``cat_class``, etc.),
    and a ``score_<profile>`` column for each profile. ``rank_<profile>``
    columns hold the 1-based rank inside that profile.
    """
    base = rank(df, weights=Weights(), filt=filt)
    if base.empty:
        for name in profiles:
            base[f"score_{name}"] = pd.Series(dtype="float64")
            base[f"rank_{name}"] = pd.Series(dtype="int64")
        return base

    out = base.drop(columns=["score", "rank"]).reset_index(drop=True)
    for name, weights in profiles.items():
        scored = rank(df, weights=weights, filt=filt).set_index("listing_id")
        out[f"score_{name}"] = (
            out["listing_id"]
            .map(scored["score"])
            .astype("float64")
        )
        out[f"rank_{name}"] = (
            out["listing_id"]
            .map(scored["rank"])
            .astype("Int64")
        )
    return out


def write_multi_parquet(
    ranked: pd.DataFrame, out: Path, profiles: dict[str, Weights]
) -> int:
    """Write a per-listing scores file consumed by the viz."""
    cols = ["listing_id", "cat_class", "crime_safety", "min_price",
            "min_bed", "max_bed", "has_negative_topic"]
    cols += [f"score_{n}" for n in profiles]
    cols += [f"rank_{n}" for n in profiles]
    df = ranked[[c for c in cols if c in ranked.columns]]
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out, index=False)
    log.info(
        "rank.write_multi", path=str(out), rows=len(df),
        profiles=list(profiles.keys()),
    )
    return len(df)


def write_csv(ranked: pd.DataFrame, out: Path, top_n: int | None = None) -> int:
    cols = [
        "rank",
        "score",
        "name",
        "address",
        "source",
        "url",
        "cat_class",
        "avg_rating",
        "review_count",
        "sentiment_mean",
        "crime_safety",
        "min_price",
        "min_bed",
        "max_bed",
        "photo_count",
        "has_negative_topic",
        "top_topics",
        "amenities",
    ]
    df = ranked[[c for c in cols if c in ranked.columns]]
    if top_n is not None:
        df = df.head(top_n)
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out, index=False)
    log.info("rank.write", path=str(out), rows=len(df))
    return len(df)


def format_markdown(ranked: pd.DataFrame, top_n: int = 25) -> str:
    df = ranked.head(top_n)
    lines = [
        "| # | Score | Name | Cat? | Rating | Reviews | Sent | Safety | $/mo | Beds | URL |",
        "|---|------:|------|------|-------:|--------:|-----:|-------:|-----:|------|-----|",
    ]
    for _, r in df.iterrows():
        rating = f"{r['avg_rating']:.1f}" if pd.notna(r["avg_rating"]) else "—"
        sent = f"{r['sentiment_mean']:.2f}" if pd.notna(r["sentiment_mean"]) else "—"
        rc = int(r["review_count"]) if pd.notna(r["review_count"]) else 0
        crime = (
            f"{int(r['crime_safety'])}"
            if "crime_safety" in r and pd.notna(r["crime_safety"])
            else "—"
        )
        price = f"${int(r['min_price']):,}" if pd.notna(r["min_price"]) else "—"
        beds = (
            f"{int(r['min_bed'])}–{int(r['max_bed'])}"
            if pd.notna(r["min_bed"]) and pd.notna(r["max_bed"])
            and r["min_bed"] != r["max_bed"]
            else (f"{int(r['min_bed'])}" if pd.notna(r["min_bed"]) else "—")
        )
        url = (r["url"] or "").replace("|", " ")
        lines.append(
            f"| {int(r['rank'])} | {r['score']:.3f} | {r['name']} | "
            f"{r['cat_class']} | {rating} | {rc} | {sent} | {crime} | {price} | {beds} | "
            f"[link]({url}) |"
        )
    return "\n".join(lines)


def load_listings(path: Path) -> pd.DataFrame:
    return pd.read_parquet(path)


def parse_weights_csv(s: str | None) -> Weights:
    """Optional override: ``"rating=0.4,sentiment=0.3,review_volume=0.1,price=0.1,photos=0.05,negative_penalty=0.05"``."""
    if not s:
        return Weights()
    fields: dict[str, float] = {}
    for kv in s.split(","):
        if "=" not in kv:
            continue
        k, v = kv.split("=", 1)
        fields[k.strip()] = float(v.strip())
    return Weights(**{k: fields.get(k, getattr(Weights(), k)) for k in Weights.__slots__})


def listings_with_signals(
    df: pd.DataFrame, fields: Iterable[str] = ("avg_rating", "sentiment_mean")
) -> int:
    return int(df[list(fields)].notna().any(axis=1).sum())
