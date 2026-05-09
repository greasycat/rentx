from __future__ import annotations

from rentx.common.config import Settings
from rentx.common.logging_setup import log
from rentx.common.models import Listing, Review

NAME = "apartmentratings"


class ApartmentRatingsSource:
    """Stub. Match by name + city, fuzzy ≥ 0.8 once enabled.

    Lower trust than Zillow / Google per plan-2; surface separately so the
    aggregator can down-weight or exclude.
    """

    name = NAME

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def enrich(self, listing: Listing) -> tuple[Listing, list[Review]]:
        log.info(
            "apartmentratings.skipped",
            reason="not_implemented",
            id=listing.listing_id[:12],
        )
        return listing, []
