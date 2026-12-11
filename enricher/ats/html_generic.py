"""Careers pages without a public API (Keka, Zoho Recruit, Darwinbox, own pages, Notion): render when the
page is a JS shell, then let the LLM list the roles from the page text + links."""
from __future__ import annotations

import logging
from urllib.parse import urljoin

from ..extract.text import links, main_text
from ..llm import prompts
from ..llm.schemas import JobListExtraction
from ..net.render import looks_like_spa
from .clients import Opening, _remote, looks_internship

log = logging.getLogger("enricher.ats.html")


async def extract_openings(ctx, url: str, html: str | None, *, company_id: int) -> list[Opening]:
    if html is None or looks_like_spa(html):
        try:
            html = await ctx.renderer.render(url)
        except Exception as exc:
            log.info("render %s failed: %s", url, exc)
            if html is None:
                return []
    text = main_text(html, url)
    job_links = [(h, t) for h, t in links(html, url) if t and len(t) < 120]
    link_text = "\n".join(f"- {t} -> {h}" for h, t in job_links[:80])
    user = ctx.llm.trim(f"PAGE URL: {url}\n\nTEXT:\n{text}\n\nLINKS:\n{link_text}", 3500)
    try:
        data, _ = await ctx.llm.complete(JobListExtraction, system=prompts.JOB_LIST, user=user, task="job_list",
                                         version=prompts.VERSIONS["job_list"], stage="openings", entity_id=company_id, max_output_tokens=2500)
    except Exception as exc:
        log.warning("job list extraction %s: %s", url, exc)
        return []
    if not data.is_careers_page:
        return []
    out = []
    for j in data.jobs:
        if not j.title:
            continue
        u = urljoin(url, j.url) if j.url else url
        out.append(Opening(title=j.title[:200], url=u, location=j.location, is_remote=_remote(j.location),
                           is_internship=j.is_internship or looks_internship(j.title), source="html"))
    return out
