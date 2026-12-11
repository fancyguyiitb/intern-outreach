"""YC companies with India in their location (community mirror yc-oss).

Checked live 2026-12-11: GET https://yc-oss.github.io/api/companies/all.json -> list of
{name, slug, website, all_locations, regions, batch, team_size, status, one_liner, industry, tags, isHiring, ...}
(6415 companies, 232 with 'India' in all_locations). No founders in this feed."""
from __future__ import annotations

import logging
import re

from ..net.denylist import DeniedURL
from ..net.fetcher import FetchError
from . import DiscoveredCompany

log = logging.getLogger("enricher.yc")
URL = "https://yc-oss.github.io/api/companies/all.json"


def batch_year(batch: str) -> int | None:
    m = re.search(r"(20\d{2})", batch or "")
    if m:
        return int(m.group(1))
    m = re.match(r"[WSF](\d{2})$", batch or "")
    return 2000 + int(m.group(1)) if m else None


async def discover(ctx) -> list[DiscoveredCompany]:
    try:
        data = await ctx.fetcher.get_json(URL, robots=False, use_cache=False)
    except (FetchError, DeniedURL) as exc:
        log.warning("yc list unavailable: %s", exc)
        return []
    out: list[DiscoveredCompany] = []
    for c in data or []:
        loc = c.get("all_locations") or ""
        regions = c.get("regions") or []
        if "india" not in loc.lower() and "India" not in regions:
            continue
        if (c.get("status") or "Active") not in ("Active", "Public"):
            continue
        y = batch_year(c.get("batch") or "")
        if y and y < ctx.settings.sources.yc_min_batch_year:
            continue
        name = (c.get("name") or "").strip()
        if not name:
            continue
        slug = c.get("slug") or ""
        src = f"https://www.ycombinator.com/companies/{slug}" if slug else "https://www.ycombinator.com/companies"
        out.append(DiscoveredCompany(
            name=name, source="yc", source_url=src, website=c.get("website") or None,
            notes={"batch": c.get("batch"), "team_size": c.get("team_size"), "one_line": c.get("one_liner"),
                   "industry": c.get("industry"), "tags": (c.get("tags") or [])[:8], "is_hiring": c.get("isHiring"),
                   "location": loc, "stage": "yc"},
        ))
    log.info("yc: %d Indian companies (batch >= %d)", len(out), ctx.settings.sources.yc_min_batch_year)
    return out
