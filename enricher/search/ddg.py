"""DuckDuckGo's HTML results page (https://html.duckduckgo.com/html/?q=...). No key, no browser.

Checked 2026-12-11: html.duckduckgo.com/robots.txt is `User-agent: * / Allow: /`. Results are
`a.result__a` (href = //duckduckgo.com/l/?uddg=<real url>) and `a.result__snippet`.
Rules: honest UA, one query per `per_request_interval_s`, `max_queries_per_day` counted from fetch_log
(so restarts and other processes share it), pause for `pause_on_block_hours` on any non-200 or
challenge page. No LinkedIn queries; LinkedIn and people-broker hits are dropped before parsing."""
from __future__ import annotations

import logging
from datetime import timedelta
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

from selectolax.lexbor import LexborHTMLParser

from ..db import now_iso, utcnow
from ..net.denylist import DeniedURL
from ..net.fetcher import FetchBlocked, FetchError
from .base import SearchHit, SearchProvider, forbids_linkedin

log = logging.getLogger("enricher.search.ddg")
HOST = "html.duckduckgo.com"
URL = "https://html.duckduckgo.com/html/?q={q}&kl=in-en"


def _real_url(href: str) -> str:
    if href.startswith("//"):
        href = "https:" + href
    p = urlparse(href)
    if p.netloc.endswith("duckduckgo.com") and p.path.startswith("/l/"):
        q = parse_qs(p.query).get("uddg")
        if q:
            return unquote(q[0])
    return href


def parse_results(html: str) -> list[SearchHit]:
    tree = LexborHTMLParser(html)
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for res in tree.css("div.result"):
        a = res.css_first("a.result__a")
        if not a:
            continue
        url = _real_url(a.attributes.get("href") or "")
        sn = res.css_first(".result__snippet")
        if url.startswith("http") and url not in seen:
            seen.add(url)
            hits.append(SearchHit(title=a.text(strip=True), url=url, snippet=sn.text(strip=True) if sn else ""))
    return hits


def is_challenge(html: str) -> bool:
    low = html[:30000].lower()
    return ("anomaly" in low and "result__a" not in low) or "captcha" in low or "unusual traffic" in low


class DDGSearch(SearchProvider):
    name = "ddg"

    def __init__(self, ctx_settings, fetcher, db, denylist):
        self.cfg = ctx_settings.search
        self.fetcher = fetcher
        self.db = db
        self.denylist = denylist

    async def _paused(self) -> bool:
        v = await self.db.get_meta("search:ddg:paused_until")
        return bool(v and v > now_iso())

    async def _used_today(self) -> int:
        start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")
        return int(await self.db.scalar("SELECT COUNT(*) FROM fetch_log WHERE host=? AND ts>=? AND kind='search'", (HOST, start), 0))

    async def available(self, stage: str | None = None) -> bool:
        if await self._paused() or await self._used_today() >= self.cfg.max_queries_per_day:
            return False
        if stage == "resolve_domain":
            start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")
            used = int(await self.db.scalar("SELECT COUNT(*) FROM ledger WHERE service='ddg' AND stage='resolve_domain' AND ts>=?", (start,), 0))
            return used < self.cfg.resolve_daily_share
        return True

    async def search(self, query: str, *, count: int = 8, stage: str = "") -> list[SearchHit]:
        if forbids_linkedin(query):
            raise ValueError("LinkedIn queries are banned (PLAN §0.4)")
        if not await self.available():
            return []
        url = URL.format(q=quote_plus(query))
        try:
            r = await self.fetcher.get(url, kind="search", rate_key="ddg", min_interval=self.cfg.per_request_interval_s, use_cache=False)
        except FetchBlocked as exc:
            await self._pause(str(exc))
            return []
        except (FetchError, DeniedURL) as exc:
            # timeouts are DuckDuckGo's soft way of saying "slower": widen our interval for this process
            cur = self.fetcher.limiter.interval_for("ddg")
            self.fetcher.limiter.set_interval("ddg", min(cur * 1.5, 30.0))
            log.warning("ddg %r: %s (interval now %.0fs)", query, exc, self.fetcher.limiter.interval_for("ddg"))
            return []
        try:
            await self.db.execute("INSERT INTO ledger(service,units,cost_usd,stage,detail,ts) VALUES('ddg',1,0,?,?,?)", (stage, query[:200], now_iso()))
        except Exception:
            pass
        if r.status != 200 or is_challenge(r.text):
            await self._pause(f"HTTP {r.status} or challenge page")
            return []
        hits = [h for h in parse_results(r.text) if not self.denylist.discard_search_result(h.url)]
        return hits[:count]

    async def _pause(self, reason: str) -> None:
        until = (utcnow() + timedelta(hours=self.cfg.pause_on_block_hours)).isoformat(timespec="seconds")
        await self.db.set_meta("search:ddg:paused_until", until)
        await self.db.set_meta("search:ddg:pause_reason", reason[:200])
        log.warning("ddg search paused until %s: %s", until, reason)
