"""Indian funding news -> recently funded startups (+ founders named in the article).

Checked live 2026-12-11 (see docs/enricher/sources.md):
  Entrackr weekly reports: listing https://entrackr.com/weekly-funding-report-weekly-funding-report
    -> article links /report/weekly-funding-report-weekly-funding-report/funding-and-acquisitions-in-indian-startups-this-week-...
  Inc42 'Funding Galore': listing https://inc42.com/tag/funding-galore/
    -> article links https://inc42.com/buzz/...indian-startups-raised...this-week/
Both robots.txt files allow these pages for '*'. Only the listing page and the newest articles are fetched."""
from __future__ import annotations

import logging
import re
from urllib.parse import urljoin

from ..db import now_iso
from ..extract.text import links, main_text
from ..llm import prompts
from ..llm.schemas import FundingExtraction
from ..net.denylist import DeniedURL
from ..net.fetcher import FetchError
from . import DiscoveredCompany

log = logging.getLogger("enricher.funding")

LISTINGS = {
    "entrackr": ("https://entrackr.com/weekly-funding-report-weekly-funding-report",
                 re.compile(r"^https://entrackr\.com/report/[^?#]*funding[^?#]*$", re.I)),
    "inc42": ("https://inc42.com/tag/funding-galore/",
              re.compile(r"^https://inc42\.com/buzz/[^?#]*(raised|funding)[^?#]*this-week/?$", re.I)),
}


async def article_links(ctx, source: str) -> list[str]:
    listing, pattern = LISTINGS[source]
    html = await ctx.fetcher.get_text(listing, use_cache=False)
    if not html:
        log.warning("%s listing page unavailable", source)
        return []
    out: list[str] = []
    for href, _text in links(html, listing):
        if pattern.match(href) and href not in out:
            out.append(href)
    return out


async def discover(ctx, source: str) -> list[DiscoveredCompany]:
    urls = await article_links(ctx, source)
    done = {r["url"] for r in await ctx.db.fetchall("SELECT url FROM source_items WHERE source=?", (f"funding:{source}",))}
    fresh = [u for u in urls if u not in done][: ctx.settings.sources.funding_articles_per_run]
    out: list[DiscoveredCompany] = []
    for url in fresh:
        try:
            html = await ctx.fetcher.get_text(url)
        except (FetchError, DeniedURL) as exc:
            log.warning("funding article %s: %s", url, exc)
            continue
        if not html:
            continue
        text = ctx.llm.trim(main_text(html, url), 6000)
        try:
            data, _ = await ctx.llm.complete(FundingExtraction, system=prompts.FUNDING, user=text, task="funding",
                                             version=prompts.VERSIONS["funding"], stage="discover", max_output_tokens=3000)
        except Exception as exc:
            log.warning("funding extraction failed for %s: %s", url, exc)
            continue
        for s in data.startups:
            name = (s.name or "").strip()
            if len(name) < 2:
                continue
            dc = DiscoveredCompany(name=name, source="funding_news", source_url=url,
                                   notes={"amount": s.amount, "stage": s.stage, "date": s.date, "city": s.city,
                                          "sector": s.sector, "one_line": s.one_line, "publisher": source})
            for f in s.founders:
                if f and len(f.split()) >= 2:
                    dc.people_hints.append({"full_name": f.strip(), "title": "Founder", "source_url": url})
            out.append(dc)
        await ctx.db.execute("INSERT OR REPLACE INTO source_items(url,source,processed_at,note) VALUES(?,?,?,?)",
                             (url, f"funding:{source}", now_iso(), f"{len(data.startups)} startups"))
    log.info("funding_news/%s: %d article(s) -> %d startups", source, len(fresh), len(out))
    return out
