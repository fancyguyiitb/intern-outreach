"""SearchProvider interface. Results from deny-listed/discarded hosts are dropped before anyone sees them."""
from __future__ import annotations

import logging
from dataclasses import dataclass

log = logging.getLogger("enricher.search")


@dataclass
class SearchHit:
    title: str
    url: str
    snippet: str


class SearchProvider:
    name = "none"

    async def search(self, query: str, *, count: int = 5, stage: str = "") -> list[SearchHit]:
        raise NotImplementedError


class NullSearch(SearchProvider):
    """Used when no search key is configured: every query returns nothing (and says so once)."""

    name = "null"
    _warned = False

    async def search(self, query: str, *, count: int = 5, stage: str = "") -> list[SearchHit]:
        if not NullSearch._warned:
            log.info("no BRAVE_API_KEY: search-dependent steps are skipped")
            NullSearch._warned = True
        return []


def forbids_linkedin(query: str) -> bool:
    return "linkedin" in query.lower()
