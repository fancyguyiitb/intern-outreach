"""Shared async HTTP client: concurrency cap, per-domain politeness delay, robots.txt, retries."""
from __future__ import annotations

import asyncio
import logging
import time
import urllib.robotparser
from urllib.parse import urlparse

import httpx

from .config import settings

log = logging.getLogger("radar.http")


class Fetcher:
    def __init__(self, workers: int | None = None, respect_robots: bool = True):
        self.sem = asyncio.Semaphore((workers or settings.workers) * 2)
        self.client = httpx.AsyncClient(
            headers={"User-Agent": settings.user_agent, "Accept-Language": "en"},
            timeout=settings.request_timeout,
            follow_redirects=True,
            limits=httpx.Limits(max_connections=(workers or settings.workers) * 3, max_keepalive_connections=(workers or settings.workers)),
        )
        self._domain_next: dict[str, float] = {}
        self._domain_locks: dict[str, asyncio.Lock] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self.respect_robots = respect_robots
        self.requests = 0
        self.errors = 0

    async def aclose(self):
        await self.client.aclose()

    async def _polite_wait(self, host: str):
        lock = self._domain_locks.setdefault(host, asyncio.Lock())
        async with lock:
            wait = self._domain_next.get(host, 0) - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._domain_next[host] = time.monotonic() + settings.per_domain_delay

    async def _allowed(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        p = urlparse(url)
        host = p.netloc
        if host not in self._robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                r = await self.client.get(f"{p.scheme}://{host}/robots.txt")
                if r.status_code == 200 and len(r.text) < 200_000:
                    rp.parse(r.text.splitlines())
                    self._robots[host] = rp
                else:
                    self._robots[host] = None
            except Exception:
                self._robots[host] = None
        rp = self._robots.get(host)
        if rp is None:
            return True
        try:
            return rp.can_fetch("*", url)
        except Exception:
            return True

    async def get(self, url: str, *, polite: bool = True, robots: bool = True, retries: int = 2,
                  headers: dict | None = None, max_bytes: int = 3_000_000) -> httpx.Response | None:
        host = urlparse(url).netloc
        if robots and not await self._allowed(url):
            log.debug("robots disallow %s", url)
            return None
        for attempt in range(retries + 1):
            async with self.sem:
                if polite:
                    await self._polite_wait(host)
                try:
                    self.requests += 1
                    async with self.client.stream("GET", url, headers=headers) as r:
                        if r.status_code in (429, 503) and attempt < retries:
                            await asyncio.sleep(2 * (attempt + 1))
                            continue
                        body = b""
                        async for chunk in r.aiter_bytes():
                            body += chunk
                            if len(body) > max_bytes:
                                break
                        r._content = body  # noqa: SLF001
                        return r
                except (httpx.HTTPError, asyncio.TimeoutError, ValueError) as e:
                    self.errors += 1
                    if attempt >= retries:
                        log.debug("GET %s failed: %s", url, e)
                        return None
                    await asyncio.sleep(1)
        return None

    async def get_text(self, url: str, **kw) -> str | None:
        r = await self.get(url, **kw)
        if r is None or r.status_code >= 400:
            return None
        ctype = r.headers.get("content-type", "")
        if "text" not in ctype and "xml" not in ctype and "json" not in ctype and ctype:
            return None
        try:
            return r.text
        except Exception:
            return None

    async def get_json(self, url: str, **kw):
        r = await self.get(url, **kw)
        if r is None or r.status_code >= 400:
            return None
        try:
            return r.json()
        except Exception:
            return None
