from __future__ import annotations

from typing import Protocol

from rentx.common.models import Listing, Review


class DetailSource(Protocol):
    name: str

    async def enrich(self, listing: Listing) -> tuple[Listing, list[Review]]:
        """Fetch the detail page for ``listing``; return updated Listing + reviews.

        Implementations should preserve fields they cannot determine (rather
        than overwriting with None) and never raise on a single-listing failure
        — return ``(listing, [])`` and let the orchestrator decide.
        """
        ...
