"""Common Crawl URL index: every page Common Crawl fetched on a domain, without spending web searches.

Checked live 2026-12-12: https://index.commoncrawl.org/collinfo.json lists the monthly indexes (newest first,
e.g. CC-MAIN-2026-47 with "cdx-api"); GET <cdx-api>?url=<domain>/*&output=json&fl=url,status&limit=N returns one
JSON object per line (razorpay.com -> 1,470 URLs incl. /blog/author/<name>/). The server sometimes answers 502;
we retry once and otherwise skip the domain until the next run. index.commoncrawl.org/robots.txt disallows
crawlers but says explicitly that this "doesn't mean that you should not talk to the CDX API".
Results are cached per domain for 30 days in the `cc_pages` meta key."""
from __future__ import annotations

import json
import logging
import re
from urllib.parse import urlparse

from ..db import dumps, loads, now_iso
from ..net.denylist import DeniedURL
from ..net.fetcher import FetchError, days_ago

log = logging.getLogger("enricher.commoncrawl")
COLLINFO = "https://index.commoncrawl.org/collinfo.json"

# whole path segments only ("/inventory-management" is a blog post, "/management-team" is a page about people)
PEOPLE_SEGMENT = re.compile(r"^(our-)?(team|teams|leadership|leadership-team|management|management-team|founders?|people|our-people|"
                            r"about|about-us|who-we-are|our-story|board|board-of-directors|executive-team|executives|newsroom|press|"
                            r"contact|contact-us|speakers?|authors?|company)$", re.I)
RANK = [("leadership", 0), ("management", 0), ("founder", 0), ("team", 1), ("people", 1), ("executive", 1), ("about", 2),
        ("who-we-are", 2), ("our-story", 3), ("board", 3), ("newsroom", 4), ("press", 4), ("contact", 5), ("speaker", 5), ("author", 6)]


async def _index_url(ctx) -> str | None:
    cached = await ctx.db.get_meta("cc:index")
    at = await ctx.db.get_meta("cc:index_at")
    if cached and at and (days_ago(at) or 99) < 7:
        return cached
    try:
        data = await ctx.fetcher.get_json(COLLINFO, robots=False, rate_key="commoncrawl", min_interval=2.0, use_cache=False)
    except (FetchError, DeniedURL) as exc:
        log.info("common crawl index list unavailable: %s", exc)
        return cached
    if data and isinstance(data, list) and data[0].get("cdx-api"):
        await ctx.db.set_meta("cc:index", data[0]["cdx-api"])
        await ctx.db.set_meta("cc:index_at", now_iso())
        return data[0]["cdx-api"]
    return cached


def _rank(url: str) -> int:
    path = urlparse(url).path.lower()
    for word, r in RANK:
        if word in path:
            return r * 10 + path.count("/")
    return 99


def pick_pages(urls: list[str], domain: str, limit: int = 12) -> list[str]:
    """Team/leadership/about-like pages on this domain, best first, one per path, no assets or query strings."""
    seen: set[str] = set()
    out: list[str] = []
    for u in urls:
        p = urlparse(u)
        host = p.netloc.lower().split(":")[0]
        if not (host == domain or host.endswith("." + domain)):
            continue
        path = p.path.rstrip("/").lower()
        if not path or re.search(r"\.(png|jpe?g|gif|svg|css|js|pdf|xml|json|ico|webp|mp4|zip)$", path):
            continue
        segs = [x for x in path.split("/") if x]
        if not segs or len(segs) > 3 or not any(PEOPLE_SEGMENT.match(x) for x in segs):
            continue
        # /blog/author/<name> is fine; /blog/<post-about-teams> is not
        if not PEOPLE_SEGMENT.match(segs[-1]) and not (len(segs) >= 2 and segs[-2] in ("author", "authors", "team", "people", "leadership")):
            continue
        if re.search(r"/(page|tag|category)/|\d{4}/\d{2}/", path):
            continue
        key = host + path
        if key in seen:
            continue
        seen.add(key)
        out.append(f"https://{host}{p.path}")
    out.sort(key=_rank)
    return out[:limit]


async def domain_pages(ctx, domain: str, limit: int = 12) -> list[str]:
    cache = loads(await ctx.db.get_meta(f"cc:pages:{domain}"), None)
    if cache and (days_ago(cache.get("at")) or 99) < 30:
        return cache.get("pages", [])[:limit]
    idx = await _index_url(ctx)
    if not idx:
        return []
    failed = await ctx.db.get_meta(f"cc:failed:{domain}")
    if failed and (days_ago(failed) or 99) < 3:
        return []
    # all hosts of the domain (www. included); one attempt, short timeout: this is a free extra, never a bottleneck
    url = f"{idx}?url={domain}&matchType=domain&output=json&fl=url,status&limit=5000"
    text = None
    try:
        r = await ctx.fetcher.get(url, kind="any", robots=False, rate_key="commoncrawl", min_interval=2.0,
                                  use_cache=False, max_bytes=8_000_000, timeout=25)
        if r.ok:
            text = r.text
        elif r.status == 404:   # domain not in this crawl
            text = ""
    except (FetchError, DeniedURL) as exc:
        log.debug("common crawl %s: %s", domain, exc)
    if text is None:
        await ctx.db.set_meta(f"cc:failed:{domain}", now_iso())   # server trouble (502/504 are common): skip for 3 days
        return []
    urls = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if str(row.get("status", "200")) == "200" and row.get("url"):
            urls.append(row["url"])
    pages = pick_pages(urls, domain, limit=25)
    await ctx.db.set_meta(f"cc:pages:{domain}", dumps({"at": now_iso(), "pages": pages}))
    return pages[:limit]
