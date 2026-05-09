from __future__ import annotations

import hashlib
import re
from urllib.parse import urlsplit, urlunsplit


def _sha1(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8")).hexdigest()


def canonical_url(url: str) -> str:
    parts = urlsplit(url.strip())
    netloc = parts.netloc.lower()
    path = re.sub(r"/+", "/", parts.path).rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), netloc, path, "", ""))


def listing_id(source: str, url: str) -> str:
    return _sha1(f"{source}:{canonical_url(url)}")


def agent_id(name: str | None, contact: str | None) -> str:
    n = (name or "").strip().lower()
    c = (contact or "").strip().lower()
    return _sha1(f"{n}:{c}")


def review_id(listing_id_: str, text: str) -> str:
    snippet = (text or "").strip().lower()[:200]
    return _sha1(f"{listing_id_}:{snippet}")
