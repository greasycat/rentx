from __future__ import annotations

import re

TOPICS: dict[str, re.Pattern[str]] = {
    "noise": re.compile(
        r"\b(nois\w*|loud|quiet|thin\s+walls?|footsteps|partying)\b", re.IGNORECASE
    ),
    "maintenance": re.compile(
        r"\b(maintenance|repair\w*|broken|leak\w*|clogg\w*|fix\w*|work\s+order)\b",
        re.IGNORECASE,
    ),
    "roaches": re.compile(
        r"\b(roach\w*|cockroach\w*|bed\s*bugs?|bugs?|ants?|pests?|infest\w*|rats?|mice|mouse|rodents?)\b",
        re.IGNORECASE,
    ),
    "parking": re.compile(
        r"\b(parking|garage|car\s*port|tow\w*|guest\s+spot)\b", re.IGNORECASE
    ),
    "staff": re.compile(
        r"\b(staff|manager\w*|management|leasing\s+office|office|landlord|maintenance\s+(guy|man|crew|team))\b",
        re.IGNORECASE,
    ),
    "value": re.compile(
        r"\b(price\w*|rent|expensive|cheap|overprice\w*|affordable|worth|value|deal)\b",
        re.IGNORECASE,
    ),
}


def tag(text: str) -> list[str]:
    if not text:
        return []
    return [name for name, pat in TOPICS.items() if pat.search(text)]
