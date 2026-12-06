"""Company name -> website domain resolution (Clearbit autocomplete, then DuckDuckGo HTML)."""
from __future__ import annotations

import logging
import re
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

from bs4 import BeautifulSoup

from .http import Fetcher
from .util import ascii_fold, domain_of, is_media_domain

log = logging.getLogger("radar.resolve")


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", ascii_fold(s).lower())


SUFFIXES = {"ai", "app", "hq", "labs", "lab", "io", "tech", "co", "inc", "health", "bio", "robotics", "systems", "software",
            "team", "dev", "cloud", "data", "pay", "fi", "finance", "energy", "space", "games", "game", "studio", "security",
            "sec", "ml", "ly", "ify", "os", "x", "it", "eu", "us", "uk", "de", "fr", "nl", "se", "dk", "ch", "com", "net", "org", "money", "bank", "care", "med", "work", "jobs", "digital", "online", "group", "global", "technologies", "technology", "solutions", "platform", "api", "sh", "run", "build", "agent", "agents", "fund", "capital", "mobility", "auto", "biotech", "therapeutics", "tx", "rx", "bot", "bots", "hub", "ventures", "partners", "cyber", "network", "networks", "chain", "crypto", "web", "web3", "quantum", "photonics", "aero", "aerospace", "foods", "food", "farm", "farms", "home", "house", "life", "live", "now", "ar", "vr", "xr", "3d", "print", "print3d", "logistics", "freight", "ship", "shipping", "sports", "sport", "music", "media", "video", "audio", "voice", "speech", "vision", "sense", "sensing", "sensor", "sensors"}
PREFIXES = {"get", "try", "use", "join", "hello", "with", "go", "meet", "my", "the", "we", "hey", "its", "its", "team", "app", "by"}


def _plausible(name: str, domain: str) -> bool:
    if is_media_domain(domain):
        return False
    labels = domain.split(".")
    label = labels[0] if labels[0] not in ("www",) else labels[1]
    ns = _slug(name)
    ls = _slug(label)
    if not ns or not ls:
        return False
    words = name.split()
    cands = {ns}
    if len(words) >= 2:
        cands.add(_slug(words[0]) if len(_slug(words[0])) >= 4 else "")
        cands.add("".join(w[0] for w in words).lower() if len(words) >= 3 else "")
        cands.add(_slug(" ".join(words[:-1])) if words[-1].lower() in SUFFIXES else "")
    cands.discard("")
    for c in cands:
        if ls == c:
            return True
        if ls.startswith(c):
            rest = ls[len(c):]
            if rest in SUFFIXES or (rest.isdigit() and len(rest) <= 2):
                return True
        if ls.endswith(c):
            rest = ls[: -len(c)]
            if rest in PREFIXES:
                return True
    return False


async def clearbit(f: Fetcher, name: str) -> str | None:
    data = await f.get_json(f"https://autocomplete.clearbit.com/v1/companies/suggest?query={quote_plus(name)}", polite=False, robots=False)
    if not data:
        return None
    for hit in data[:5]:
        dom = (hit.get("domain") or "").lower()
        if dom and _plausible(name, dom):
            return dom
    return None


async def duckduckgo(f: Fetcher, name: str, hint: str = "startup") -> str | None:
    q = quote_plus(f"{name} {hint}")
    html = await f.get_text(f"https://html.duckduckgo.com/html/?q={q}", polite=True, robots=False)
    if not html:
        return None
    soup = BeautifulSoup(html, "lxml")
    for a in soup.select("a.result__a, a.result__url"):
        href = a.get("href") or ""
        if "uddg=" in href:
            href = unquote(parse_qs(urlparse(href).query).get("uddg", [""])[0])
        dom = domain_of(href)
        if dom and _plausible(name, dom):
            return dom
    return None


async def resolve_domain(f: Fetcher, name: str) -> str | None:
    for fn in (clearbit, duckduckgo):
        try:
            d = await fn(f, name)
        except Exception as e:  # resolution is best-effort
            log.debug("%s failed for %s: %s", fn.__name__, name, e)
            d = None
        if d:
            return d
    return None
