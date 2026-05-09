from __future__ import annotations

from typing import AsyncIterator, Protocol

from rentx.common.models import Listing
from rentx.search.query import SearchQuery


class SearchSource(Protocol):
    name: str

    def search(self, query: SearchQuery) -> AsyncIterator[Listing]: ...
