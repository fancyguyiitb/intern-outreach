"""Y Combinator companies via the public yc-oss mirror. Recent batches == recently funded."""
from __future__ import annotations

import logging
import re
from datetime import datetime

from ..config import settings
from ..http import Fetcher
from ..util import detect_region, domain_of

log = logging.getLogger("radar.yc")
URL = "https://yc-oss.github.io/api/companies/all.json"

SEASON_MONTH = {"winter": 1, "spring": 4, "summer": 7, "fall": 10}


def batch_date(batch: str) -> datetime | None:
    m = re.match(r"(Winter|Spring|Summer|Fall)\s+(\d{4})", batch or "")
    if not m:
        m2 = re.match(r"([WSF])(\d{2})", batch or "")
        if not m2:
            return None
        season = {"W": "winter", "S": "summer", "F": "fall"}[m2.group(1)]
        year = 2000 + int(m2.group(2))
    else:
        season, year = m.group(1).lower(), int(m.group(2))
    return datetime(year, SEASON_MONTH[season], 1)


async def discover(f: Fetcher, batches_back: int | None = None) -> list[dict]:
    batches_back = batches_back or settings.yc_batches
    data = await f.get_json(URL, polite=False, robots=False, max_bytes=50_000_000)
    if not data:
        log.warning("YC feed unavailable")
        return []
    dated = [(batch_date(c.get("batch") or ""), c) for c in data]
    dated = [(d, c) for d, c in dated if d]
    batches = sorted({d for d, _ in dated}, reverse=True)[:batches_back]
    keep = set(batches)
    out = []
    for d, c in dated:
        if d not in keep or c.get("status") not in (None, "Active", "Public"):
            continue
        if (c.get("team_size") or 0) > settings.max_team_size:
            continue
        loc = c.get("all_locations") or ""
        regions = " ".join(c.get("regions") or [])
        region = detect_region(loc + " " + regions)
        if "United States" in regions:
            region = "US"
        elif "Europe" in regions and region not in ("UK",):
            region = region or "EU"
        if region not in settings.regions:
            continue
        out.append({
            "name": c["name"],
            "website": c.get("website"),
            "domain": domain_of(c.get("website")),
            "region": region,
            "location": loc,
            "description": c.get("one_liner"),
            "source": "yc",
            "source_ref": c.get("url"),
            "funding_round": "YC " + (c.get("batch") or ""),
            "funding_date": d.strftime("%Y-%m-%d"),
            "team_size": c.get("team_size"),
            "batch": c.get("batch"),
            "article_url": c.get("url"),
            "is_hiring": bool(c.get("isHiring")),
        })
    log.info("YC: %d companies from batches %s", len(out), [b.strftime("%Y-%m") for b in batches])
    return out
