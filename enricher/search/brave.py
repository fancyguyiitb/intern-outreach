"""Brave Search API (https://api.search.brave.com/res/v1/web/search). Budget-capped per query, <= 1 req/s.
Endpoint shape is Brave's documented one; it is only exercised when BRAVE_API_KEY is set."""
from __future__ import annotations

import logging
import os

import httpx

from ..budget import Budget, BudgetExceeded
from ..db import Database, now_iso
from ..net.denylist import Denylist
from .base import SearchHit, SearchProvider, forbids_linkedin

log = logging.getLogger("enricher.search.brave")
URL = "https://api.search.brave.com/res/v1/web/search"


class BraveSearch(SearchProvider):
    name = "brave"

    def __init__(self, budget: Budget, denylist: Denylist, db: Database, api_key: str | None = None, daily_max: int | None = None):
        self.key = api_key or os.getenv("BRAVE_API_KEY", "").strip()
        self.budget = budget
        self.denylist = denylist
        self.db = db
        self.daily_max = daily_max
        self.client = httpx.AsyncClient(timeout=15, headers={"Accept": "application/json", "X-Subscription-Token": self.key})
        import asyncio

        self._gate = asyncio.Lock()
        self._next = 0.0

    @property
    def configured(self) -> bool:
        return bool(self.key)

    async def available(self, stage: str | None = None) -> bool:
        if not self.key:
            return False
        st = await self.budget.status("brave")
        if st.month_used + 1 > st.month_cap:
            return False
        if self.daily_max is not None and st.day_used + 1 > self.daily_max:
            return False
        return st.day_used + 1 <= st.day_cap

    async def search(self, query: str, *, count: int = 5, stage: str = "") -> list[SearchHit]:
        if not self.key:
            return []
        if forbids_linkedin(query):
            raise ValueError("LinkedIn queries are banned (PLAN §0.4)")
        if not await self.available(stage):
            return []
        try:
            await self.budget.check("brave", 1)
        except BudgetExceeded as exc:
            log.warning("brave: %s", exc)
            return []
        import asyncio, time

        async with self._gate:
            wait = self._next - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._next = time.monotonic() + 1.05
            try:
                r = await self.client.get(URL, params={"q": query, "count": min(count, 10), "country": "IN", "search_lang": "en"})
            except httpx.HTTPError as exc:
                log.warning("brave request failed: %s", exc)
                return []
        await self.budget.record("brave", 1, 0.0, stage, query[:200])
        if r.status_code != 200:
            log.warning("brave HTTP %s: %s", r.status_code, r.text[:200])
            return []
        data = r.json()
        hits: list[SearchHit] = []
        for item in (data.get("web") or {}).get("results", []) or []:
            url = item.get("url") or ""
            if not url or self.denylist.discard_search_result(url):
                continue
            hits.append(SearchHit(title=item.get("title") or "", url=url, snippet=item.get("description") or ""))
        return hits

    async def aclose(self) -> None:
        await self.client.aclose()
