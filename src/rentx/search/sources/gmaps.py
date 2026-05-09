from __future__ import annotations

from typing import AsyncIterator

from rentx.common.config import Settings
from rentx.common.logging_setup import log
from rentx.common.models import Listing
from rentx.search.query import SearchQuery

NAME = "gmaps"


class GMapsSource:
    """Stub. Wire up Places API or scraped Maps once an API key is set."""

    name = NAME

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def search(self, query: SearchQuery) -> AsyncIterator[Listing]:
        log.info("gmaps.skipped", reason="not_implemented")
        if False:  # type-checker: keep this an async generator
            yield  # pragma: no cover
