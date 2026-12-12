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
            log.info("web search is off (search.provider: none): search-dependent steps are skipped")
            NullSearch._warned = True
        return []


def forbids_linkedin(query: str) -> bool:
    return "linkedin" in query.lower()


class FallbackSearch(SearchProvider):
    """DuckDuckGo first; Brave only when DuckDuckGo is unavailable (daily cap / paused) or returned nothing,
    and only for the stages listed (people). Keeps Brave inside its free monthly credit and a small daily max."""

    name = "ddg+brave"

    def __init__(self, primary, fallback, fallback_stages: tuple[str, ...] = ("people",)):
        self.primary, self.fallback, self.stages = primary, fallback, fallback_stages

    async def available(self, stage: str | None = None) -> bool:
        if await self.primary.available(stage):
            return True
        return stage in self.stages and await self.fallback.available(stage)

    async def search(self, query: str, *, count: int = 8, stage: str = "") -> list[SearchHit]:
        hits: list[SearchHit] = []
        if await self.primary.available(stage):
            hits = await self.primary.search(query, count=count, stage=stage)
        if not hits and stage in self.stages and await self.fallback.available(stage):
            log.info("brave fallback for %r", query)
            hits = await self.fallback.search(query, count=count, stage=stage)
        return hits

    async def aclose(self) -> None:
        if hasattr(self.fallback, "aclose"):
            await self.fallback.aclose()
