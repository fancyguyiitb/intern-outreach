"""The one HTTP client everything uses: honest User-Agent, deny-list, robots.txt (+Crawl-delay),
per-host rate limit, timeouts, body size cap, content-type whitelist, conditional GET cache, fetch_log."""
from __future__ import annotations

import logging
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import httpx

from ..config import Settings
from ..db import Database, now_iso
from .denylist import DeniedURL, Denylist
from .ratelimit import HostLimiter
from .robots import Robots

log = logging.getLogger("enricher.fetch")

KIND_TYPES = {
    "html": ("text/html", "application/xhtml+xml", "text/plain"),
    "json": ("application/json", "text/json", "application/vnd.api+json", "text/plain", "application/javascript"),
    "xml": ("application/xml", "text/xml", "application/rss+xml", "application/atom+xml", "text/plain"),
    "any": ("text/", "application/json", "application/xml", "application/xhtml", "application/rss", "application/atom"),
    "search": ("text/html",),
}


class FetchError(Exception):
    pass


class RobotsDisallowed(FetchError):
    pass


class FetchBlocked(FetchError):
    """403/429/CAPTCHA-like answer: the site does not want automated reads right now."""


@dataclass
class FetchResult:
    url: str
    final_url: str
    status: int
    content_type: str
    body: bytes
    from_cache: bool = False
    headers: dict = field(default_factory=dict)

    @property
    def text(self) -> str:
        for enc in ("utf-8", "cp1252", "latin-1"):
            try:
                return self.body.decode(enc)
            except UnicodeDecodeError:
                continue
        return self.body.decode("utf-8", errors="replace")

    def json(self):
        import json

        return json.loads(self.text)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    @property
    def host(self) -> str:
        return urlparse(self.final_url or self.url).netloc.lower()


class Fetcher:
    def __init__(self, settings: Settings, db: Database | None, denylist: Denylist | None = None):
        self.settings = settings
        self.db = db
        self.denylist = denylist or Denylist()
        f = settings.fetch
        self.user_agent = f.resolved_user_agent()
        self.client = httpx.AsyncClient(
            headers={"User-Agent": self.user_agent, "Accept-Language": "en-IN,en;q=0.9",
                     "Accept": "text/html,application/xhtml+xml,application/json,application/xml;q=0.9,*/*;q=0.5"},
            timeout=httpx.Timeout(f.timeout_s, connect=10),
            follow_redirects=True,
            http2=False,   # httpx+h2 raises ProtocolError (SEND_SETTINGS in state CLOSED) under concurrent use
            limits=httpx.Limits(max_connections=64, max_keepalive_connections=16),
            max_redirects=6,
        )
        self.robots = Robots(self.client, self.user_agent, f.robots_cache_hours)
        self.limiter = HostLimiter(f.per_host_interval_s, f.per_host_max_concurrent)
        self.requests = 0
        self.errors = 0

    async def aclose(self) -> None:
        await self.client.aclose()

    # -- permission checks shared with the renderer -------------------------------------------
    async def check_allowed(self, url: str, *, robots: bool = True) -> None:
        self.denylist.check(url)
        if robots and not await self.robots.allowed(url):
            raise RobotsDisallowed(f"robots.txt disallows {url}")

    async def _global_wait(self, key: str) -> None:
        """Politeness shared by every process: one row per host in host_slots holds the next free moment."""
        if self.db is None:
            return
        import asyncio
        import time

        iv = self.limiter.interval_for(key)
        if iv <= 0:
            return
        now = time.time()
        try:
            row = await self.db.execute_returning(
                "INSERT INTO host_slots(host,next_at) VALUES(?,?) ON CONFLICT(host) DO UPDATE SET next_at=MAX(host_slots.next_at, ?)+? RETURNING next_at",
                (key, now + iv, now, iv),
            )
        except Exception as exc:  # never fail a fetch over the politeness table
            log.debug("host_slots: %s", exc)
            return
        if row:
            wait = (row["next_at"] - iv) - time.time()
            if wait > 0:
                await asyncio.sleep(min(wait, 120))

    class _Polite:
        def __init__(self, f: "Fetcher", key: str):
            self.f, self.key = f, key
            self.slot = f.limiter.slot(key)

        async def __aenter__(self):
            await self.slot.__aenter__()
            await self.f._global_wait(self.key)
            return self

        async def __aexit__(self, *exc):
            await self.slot.__aexit__(*exc)

    def polite(self, key: str) -> "Fetcher._Polite":
        return Fetcher._Polite(self, key)

    async def _log(self, url: str, status: int, nbytes: int, kind: str) -> None:
        if self.db is None:
            return
        try:
            await self.db.execute(
                "INSERT INTO fetch_log(url,host,status,bytes,kind,ts) VALUES(?,?,?,?,?,?)",
                (url[:1000], urlparse(url).netloc.lower(), status, nbytes, kind, now_iso()),
            )
        except Exception as exc:  # logging must never break a fetch
            log.debug("fetch_log insert failed: %s", exc)

    async def _cache_get(self, url: str):
        if self.db is None:
            return None
        return await self.db.fetchone("SELECT etag,last_modified,status,content_type,body,fetched_at FROM http_cache WHERE url=?", (url,))

    async def _cache_put(self, url: str, r: httpx.Response, body: bytes) -> None:
        if self.db is None:
            return
        etag, lm = r.headers.get("etag"), r.headers.get("last-modified")
        if not (etag or lm) or len(body) > self.settings.fetch.cache_max_body_kb * 1024:
            return
        await self.db.execute(
            "INSERT INTO http_cache(url,etag,last_modified,status,content_type,body,fetched_at) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(url) DO UPDATE SET etag=excluded.etag,last_modified=excluded.last_modified,status=excluded.status,"
            "content_type=excluded.content_type,body=excluded.body,fetched_at=excluded.fetched_at",
            (url, etag, lm, r.status_code, r.headers.get("content-type", ""), zlib.compress(body), now_iso()),
        )

    async def get(
        self, url: str, *, kind: str = "html", robots: bool = True, max_bytes: int | None = None,
        rate_key: str | None = None, min_interval: float | None = None, use_cache: bool = True,
        headers: dict | None = None, timeout: float | None = None,
    ) -> FetchResult:
        """GET with every protection applied. Raises DeniedURL / RobotsDisallowed / FetchBlocked / FetchError."""
        await self.check_allowed(url, robots=robots)
        host = urlparse(url).netloc.lower()
        key = rate_key or host
        if min_interval:
            self.limiter.set_interval(key, min_interval)
        if robots:
            cd = await self.robots.crawl_delay(url)
            if cd:
                self.limiter.set_interval(key, min(cd, 30.0))
        limit = max_bytes or int((self.settings.fetch.api_max_body_mb if kind == "json" else self.settings.fetch.max_body_mb) * 1024 * 1024)
        hdrs = dict(headers or {})
        cached = await self._cache_get(url) if use_cache else None
        if cached:
            if cached["etag"]:
                hdrs["If-None-Match"] = cached["etag"]
            if cached["last_modified"]:
                hdrs["If-Modified-Since"] = cached["last_modified"]

        async with self.polite(key):
            self.requests += 1
            try:
                async with self.client.stream("GET", url, headers=hdrs, **({"timeout": timeout} if timeout else {})) as r:
                    ctype = r.headers.get("content-type", "").lower()
                    if r.status_code == 304 and cached:
                        await self._log(url, 304, 0, kind)
                        return FetchResult(url, str(r.url), cached["status"], cached["content_type"] or "",
                                           zlib.decompress(cached["body"]), from_cache=True, headers=dict(r.headers))
                    if r.status_code in (403, 429, 503) or "captcha" in ctype:
                        await self._log(url, r.status_code, 0, kind)
                        raise FetchBlocked(f"HTTP {r.status_code} for {url}")
                    if r.status_code >= 400:
                        await self._log(url, r.status_code, 0, kind)
                        return FetchResult(url, str(r.url), r.status_code, ctype, b"", headers=dict(r.headers))
                    if ctype and not any(ctype.startswith(t) for t in KIND_TYPES.get(kind, KIND_TYPES["any"])):
                        await self._log(url, r.status_code, 0, kind)
                        raise FetchError(f"unexpected content-type {ctype!r} for {url}")
                    chunks: list[bytes] = []
                    size = 0
                    async for chunk in r.aiter_bytes():
                        size += len(chunk)
                        if size > limit:
                            await self._log(url, r.status_code, size, kind)
                            raise FetchError(f"body over {limit} bytes for {url}")
                        chunks.append(chunk)
                    body = b"".join(chunks)
                    await self._log(url, r.status_code, len(body), kind)
                    if use_cache and r.status_code == 200:
                        await self._cache_put(url, r, body)
                    return FetchResult(url, str(r.url), r.status_code, ctype, body, headers=dict(r.headers))
            except (DeniedURL, FetchError):
                self.errors += 1
                raise
            except httpx.HTTPError as exc:
                self.errors += 1
                await self._log(url, 0, 0, kind)
                raise FetchError(f"{type(exc).__name__}: {exc}") from exc

    async def get_text(self, url: str, **kw) -> str | None:
        """Convenience: body text for a 2xx HTML page, None for any failure (logged)."""
        try:
            r = await self.get(url, **kw)
        except (DeniedURL, FetchError) as exc:
            log.debug("get_text %s: %s", url, exc)
            return None
        return r.text if r.ok else None

    async def get_json(self, url: str, **kw):
        kw.setdefault("kind", "json")
        r = await self.get(url, **kw)
        if not r.ok:
            return None
        try:
            return r.json()
        except ValueError as exc:
            raise FetchError(f"invalid JSON from {url}: {exc}") from exc

    async def head_ok(self, url: str) -> tuple[bool, str]:
        """Does the site answer? Returns (ok, final_url). Used for domain guessing."""
        try:
            self.denylist.check(url)
            async with self.polite(urlparse(url).netloc.lower()):
                r = await self.client.get(url, headers={"Range": "bytes=0-2048"}, timeout=8)
            await self._log(url, r.status_code, 0, "probe")
            return r.status_code < 400, str(r.url)
        except (DeniedURL, httpx.HTTPError) as exc:
            log.debug("probe %s: %s", url, exc)
            return False, url


def days_ago(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt) / timedelta(days=1)
    except ValueError:
        return None
