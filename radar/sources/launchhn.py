"""'Launch HN' posts (YC companies announcing themselves on Hacker News) via the Algolia API."""
from __future__ import annotations

import logging
import re
import time

from ..config import settings
from ..http import Fetcher
from ..util import domain_of, is_media_domain

log = logging.getLogger("radar.launchhn")
URL = "https://hn.algolia.com/api/v1/search_by_date?query=%22Launch%20HN%22&tags=story&hitsPerPage=100&page={page}&numericFilters=created_at_i%3E{ts}"
TITLE_RE = re.compile(r"^Launch HN:\s*(?P<name>.+?)\s*(?:\((?P<batch>YC\s*[A-Z]?\w*\s*\d*)\))?\s*[–—:\-]\s+(?P<tag>.+)$")


async def discover(f: Fetcher) -> list[dict]:
    ts = int(time.time()) - settings.launch_hn_days * 86400
    out, seen = [], set()
    for page in range(10):
        data = await f.get_json(URL.format(page=page, ts=ts), polite=False, robots=False)
        hits = (data or {}).get("hits", [])
        for h in hits:
            m = TITLE_RE.match(h.get("title") or "")
            url = h.get("url")
            d = domain_of(url)
            if not m or not d or is_media_domain(d) or d in seen:
                continue
            seen.add(d)
            out.append({
                "name": m.group("name").strip(), "website": f"https://{d}", "domain": d,
                "description": m.group("tag").strip()[:300], "source": "launch_hn",
                "source_ref": f"https://news.ycombinator.com/item?id={h['objectID']}",
                "article_url": f"https://news.ycombinator.com/item?id={h['objectID']}",
                "funding_round": m.group("batch") or "Launch HN", "batch": m.group("batch"),
                "funding_date": (h.get("created_at") or "")[:10],
            })
        if len(hits) < 100:
            break
    log.info("Launch HN: %d companies", len(out))
    return out
