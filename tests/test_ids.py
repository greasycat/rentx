from __future__ import annotations

from rentx.common.ids import canonical_url, listing_id


def test_canonical_url_strips_query_and_fragment() -> None:
    a = canonical_url("https://Www.Zillow.com/foo/bar/?x=1#hash")
    b = canonical_url("https://www.zillow.com/foo/bar/")
    assert a == b == "https://www.zillow.com/foo/bar"


def test_canonical_url_dedupes_slashes() -> None:
    assert canonical_url("https://x.com//a//b/") == "https://x.com/a/b"


def test_listing_id_stable() -> None:
    a = listing_id("zillow", "https://www.zillow.com/foo/?x=1")
    b = listing_id("zillow", "https://WWW.zillow.com/foo")
    assert a == b
