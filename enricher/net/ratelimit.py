"""Per-key politeness: minimum interval between requests and a concurrency cap."""
from __future__ import annotations

import asyncio
import time


class HostLimiter:
    def __init__(self, interval_s: float, max_concurrent: int):
        self.interval = interval_s
        self.max_concurrent = max(1, max_concurrent)
        self._next: dict[str, float] = {}
        self._gate: dict[str, asyncio.Lock] = {}
        self._sem: dict[str, asyncio.Semaphore] = {}
        self._override: dict[str, float] = {}

    def set_interval(self, key: str, interval_s: float) -> None:
        """Per-key interval (e.g. robots Crawl-delay or a stricter job-board limit)."""
        self._override[key] = max(self._override.get(key, 0.0), interval_s)

    def interval_for(self, key: str) -> float:
        return max(self.interval, self._override.get(key, 0.0))

    class _Slot:
        def __init__(self, lim: "HostLimiter", key: str):
            self.lim, self.key = lim, key

        async def __aenter__(self):
            lim, key = self.lim, self.key
            sem = lim._sem.setdefault(key, asyncio.Semaphore(lim.max_concurrent))
            await sem.acquire()
            gate = lim._gate.setdefault(key, asyncio.Lock())
            async with gate:
                wait = lim._next.get(key, 0.0) - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                lim._next[key] = time.monotonic() + lim.interval_for(key)
            return self

        async def __aexit__(self, *exc):
            self.lim._sem[self.key].release()

    def slot(self, key: str) -> "HostLimiter._Slot":
        return HostLimiter._Slot(self, key)


class DailyCounter:
    """Counts events per key per UTC day (in memory; the fetch_log is the durable record)."""

    def __init__(self):
        self._day = ""
        self._counts: dict[str, int] = {}

    def _roll(self) -> None:
        day = time.strftime("%Y-%m-%d", time.gmtime())
        if day != self._day:
            self._day, self._counts = day, {}

    def count(self, key: str) -> int:
        self._roll()
        return self._counts.get(key, 0)

    def incr(self, key: str) -> int:
        self._roll()
        self._counts[key] = self._counts.get(key, 0) + 1
        return self._counts[key]

    def set(self, key: str, n: int) -> None:
        self._roll()
        self._counts[key] = n
