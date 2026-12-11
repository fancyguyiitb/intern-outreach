"""robots.txt per host, cached for N hours, including Crawl-delay for our user agent.

Own parser (RFC 9309 style) instead of urllib.robotparser, which drops a group when a blank line
follows the User-agent line (Internshala's file does exactly that) and ignores `*` / `$` wildcards.
Rules: groups = user-agent lines + their rules (blank lines allowed inside); the most specific group
for our product token wins, else `*`; longest matching pattern wins; on a tie Allow wins."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from urllib.parse import unquote, urlparse

import httpx

log = logging.getLogger("enricher.robots")


@dataclass
class Group:
    agents: list[str] = field(default_factory=list)
    rules: list[tuple[bool, str]] = field(default_factory=list)   # (allow, pattern)
    crawl_delay: float | None = None


@dataclass
class RobotsRules:
    groups: list[Group] = field(default_factory=list)
    allow_all: bool = False     # no file / unusable file
    deny_all: bool = False      # 401/403 on robots.txt

    def group_for(self, token: str) -> Group | None:
        t = token.lower()
        best: Group | None = None
        star: Group | None = None
        for g in self.groups:
            for a in g.agents:
                if a == "*":
                    star = star or g
                elif a and (a == t or a in t or t in a):
                    best = best or g
        return best or star

    def allowed(self, token: str, path: str) -> bool:
        if self.deny_all:
            return False
        if self.allow_all:
            return True
        g = self.group_for(token)
        if g is None:
            return True
        best_len, best_allow = -1, True
        for allow, pat in g.rules:
            if not pat:
                continue  # "Disallow:" (empty) means allow all
            if _match(pat, path):
                ln = len(pat)
                if ln > best_len or (ln == best_len and allow):
                    best_len, best_allow = ln, allow
        return best_allow

    def crawl_delay(self, token: str) -> float | None:
        g = self.group_for(token)
        return g.crawl_delay if g else None


def _match(pattern: str, path: str) -> bool:
    anchored = pattern.endswith("$")
    pat = pattern[:-1] if anchored else pattern
    rx = "".join(".*" if ch == "*" else re.escape(ch) for ch in pat)
    rx = "^" + rx + ("$" if anchored else "")
    return re.match(rx, path) is not None


def parse_robots(text: str) -> RobotsRules:
    rules = RobotsRules()
    cur: Group | None = None
    seen_rule = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, _, value = line.partition(":")
        key, value = key.strip().lower(), value.strip()
        if key == "user-agent":
            if cur is None or seen_rule:
                cur = Group()
                rules.groups.append(cur)
                seen_rule = False
            cur.agents.append(value.lower())
        elif key in ("allow", "disallow"):
            if cur is None:
                continue
            cur.rules.append((key == "allow", unquote(value) if "%" in value else value))
            seen_rule = True
        elif key == "crawl-delay":
            if cur is not None:
                try:
                    cur.crawl_delay = float(value)
                except ValueError:
                    pass
                seen_rule = True
        # sitemap / host / others: ignored
    return rules


@dataclass
class RobotsEntry:
    rules: RobotsRules
    fetched_at: float


class Robots:
    def __init__(self, client: httpx.AsyncClient, user_agent: str, cache_hours: int = 24):
        self.client = client
        self.user_agent = user_agent
        self.ttl = cache_hours * 3600
        self._cache: dict[str, RobotsEntry] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _ua_token(self) -> str:
        return (self.user_agent.split("/")[0].split(" ")[0] or "*").lower()

    async def _load(self, scheme: str, host: str) -> RobotsEntry:
        url = f"{scheme}://{host}/robots.txt"
        rules = RobotsRules(allow_all=True)
        try:
            r = await self.client.get(url, timeout=10, follow_redirects=True)
            ctype = r.headers.get("content-type", "").lower()
            if r.status_code == 200 and len(r.content) < 500_000 and "html" not in ctype:
                rules = parse_robots(r.text)
            elif r.status_code in (401, 403):
                rules = RobotsRules(deny_all=True)  # RFC 9309 §2.3.1.3: treat as fully disallowed
        except Exception as exc:  # network trouble: fail open on robots but log it
            log.debug("robots.txt for %s unavailable: %s", host, exc)
        return RobotsEntry(rules, time.monotonic())

    async def entry(self, url: str) -> RobotsEntry:
        p = urlparse(url)
        host = p.netloc.lower()
        e = self._cache.get(host)
        if e and time.monotonic() - e.fetched_at < self.ttl:
            return e
        lock = self._locks.setdefault(host, asyncio.Lock())
        async with lock:
            e = self._cache.get(host)
            if e and time.monotonic() - e.fetched_at < self.ttl:
                return e
            e = await self._load(p.scheme or "https", host)
            self._cache[host] = e
            return e

    @staticmethod
    def _path(url: str) -> str:
        p = urlparse(url)
        path = p.path or "/"
        if p.query:
            path += "?" + p.query
        return path

    async def allowed(self, url: str) -> bool:
        if urlparse(url).path == "/robots.txt":
            return True
        e = await self.entry(url)
        return e.rules.allowed(self._ua_token(), self._path(url))

    async def crawl_delay(self, url: str) -> float | None:
        e = await self.entry(url)
        return e.rules.crawl_delay(self._ua_token())

    def preload(self, host: str, robots_txt: str) -> None:
        """For tests: install a robots.txt without fetching."""
        self._cache[host.lower()] = RobotsEntry(parse_robots(robots_txt), time.monotonic())
