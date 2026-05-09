from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Iterable

from rentx.common.ids import review_id
from rentx.common.models import Review

MIN_TEXT_LEN = 20
MAX_REPEAT_RATIO = 0.40


def _is_repetitive(text: str) -> bool:
    """Return True if any single character makes up >40% of the text."""
    if not text:
        return True
    chars = [c for c in text.lower() if not c.isspace()]
    if not chars:
        return True
    most_common, count = Counter(chars).most_common(1)[0]
    return (count / len(chars)) > MAX_REPEAT_RATIO


def _is_english(text: str) -> bool:
    try:
        from langdetect import DetectorFactory, detect

        DetectorFactory.seed = 0
        return detect(text) == "en"
    except Exception:
        # langdetect raises on too-short / no-feature input; treat as not-english.
        return False


def parse_date(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        import dateparser
    except ImportError:
        return None
    parsed = dateparser.parse(
        raw,
        settings={"RETURN_AS_TIMEZONE_AWARE": True, "TIMEZONE": "UTC"},
    )
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def is_valid(text: str) -> bool:
    """Spam/length/language gates. Apply before storing."""
    if not text or len(text.strip()) < MIN_TEXT_LEN:
        return False
    if _is_repetitive(text):
        return False
    if not _is_english(text):
        return False
    return True


def dedupe(reviews: Iterable[Review]) -> list[Review]:
    """Drop duplicate (listing_id, text-prefix) pairs. Keep first."""
    seen: set[str] = set()
    out: list[Review] = []
    for r in reviews:
        rid = review_id(r.listing_id, r.text)
        if rid in seen:
            continue
        seen.add(rid)
        # Re-stamp review_id so callers don't have to.
        out.append(r.model_copy(update={"review_id": rid}))
    return out
