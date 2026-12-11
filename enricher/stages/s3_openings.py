"""Stage 3: careers page -> ATS -> openings; keyword prefilter; one LLM call scores the survivors.
Re-run per company every recrawl.openings_days (the orchestrator re-arms the job). Then -> classify."""
from __future__ import annotations

import logging
import re

from ..ats import careers_finder, clients, html_generic
from ..ats.detect import API_ATS
from ..context import Context
from ..db import dumps, loads, now_iso
from ..llm import prompts
from ..llm.schemas import OpeningMatchBatch
from ..net.denylist import DeniedURL
from ..net.fetcher import FetchError
from ..queue import Job
from .common import company_extra, get_company, set_extra, update_company, upsert_opening

log = logging.getLogger("enricher.openings")
MAX_SCORED = 15


def _kw(words: list[str]) -> re.Pattern | None:
    words = [w for w in words if w.strip()]
    return re.compile("|".join(re.escape(w.lower()) for w in words), re.I) if words else None


async def run(ctx: Context, job: Job) -> None:
    c = await get_company(ctx, job.entity_id)
    if not c or c["status"] == "rejected" or not c["domain"]:
        return
    domain = c["domain"]
    extra = company_extra(c)
    info = await careers_finder.find(ctx.fetcher, domain, c.get("website"))
    pages = {}
    if info.homepage_html:
        pages["home"] = info.homepage_html
    if info.careers_html:
        pages["careers"] = info.careers_html
    fields = {"openings_checked_at": now_iso()}
    if info.careers_url:
        fields["careers_url"] = info.careers_url
    if info.ats:
        fields.update(ats_type=info.ats, ats_slug=info.ats_slug)

    found: list[clients.Opening] = []
    if info.ats in API_ATS and info.ats_slug:
        res = await clients.fetch_openings(ctx.fetcher, info.ats, info.ats_slug)
        if res is not None:
            found = res
    if not found and info.careers_url and not ctx.fetcher.denylist.is_denied_host(info.careers_url):
        # Indian ATS / own page / Workable without a feed: HTML + LLM
        html = info.careers_html if (info.careers_url == (c.get("careers_url") or info.careers_url)) else None
        if info.ats_url and info.ats not in API_ATS:
            try:
                r = await ctx.fetcher.get(info.ats_url, kind="html")
                html = r.text if r.ok else None
                info.careers_url = r.final_url
            except (FetchError, DeniedURL) as exc:
                log.info("ats page %s: %s", info.ats_url, exc)
        found = await html_generic.extract_openings(ctx, info.careers_url, html, company_id=c["id"])

    # store everything we saw (plus openings that came with the discovery, already in the table)
    for o in found:
        await upsert_opening(ctx, c["id"], {"title": o.title, "location": o.location, "url": o.url, "posted_at": o.posted_at,
                                            "is_remote": o.is_remote, "is_internship": o.is_internship, "description": o.description,
                                            "source": o.source, "skills": o.skills})
    # cache the page text for the classifier so it does not fetch again
    from ..extract.text import main_text

    extra["page_text"] = {k: ctx.llm.trim(main_text(v), 1500) for k, v in pages.items()}
    await set_extra(ctx, c["id"], extra)
    await update_company(ctx, c["id"], **fields)

    await score_openings(ctx, c["id"])
    await ctx.queue.enqueue("classify", "company", c["id"])


async def score_openings(ctx: Context, company_id: int) -> None:
    rows = await ctx.db.fetchall("SELECT * FROM openings WHERE company_id=? AND role_match IS NULL ORDER BY is_internship DESC, id DESC", (company_id,))
    if not rows:
        return
    p = ctx.profile
    inc, exc = _kw(p.keywords_include + p.roles), _kw(p.keywords_exclude)
    want_intern = "internship" in p.employment and len(p.employment) == 1
    survivors = []
    for r in rows:
        hay = f"{r['title']} {r['location'] or ''} {' '.join(loads(r['skills'], []))} {(r['description_text'] or '')[:600]}"
        if exc and exc.search(r["title"]):
            await ctx.db.execute("UPDATE openings SET role_match=0, match_reasons='excluded keyword in title', updated_at=? WHERE id=?", (now_iso(), r["id"]))
            continue
        if want_intern and not r["is_internship"] and not re.search(r"intern|trainee|fresher|graduate|junior|entry", r["title"], re.I):
            await ctx.db.execute("UPDATE openings SET role_match=0.05, match_reasons='not an internship/entry role', updated_at=? WHERE id=?", (now_iso(), r["id"]))
            continue
        if inc and not inc.search(hay) and not r["is_internship"]:
            await ctx.db.execute("UPDATE openings SET role_match=0.1, match_reasons='no profile keywords', updated_at=? WHERE id=?", (now_iso(), r["id"]))
            continue
        survivors.append(r)
    survivors = survivors[:MAX_SCORED]
    if not survivors:
        return
    lines = []
    for i, r in enumerate(survivors):
        desc = (r["description_text"] or "")[:400].replace("\n", " ")
        lines.append(f"[{i}] {r['title']} | location: {r['location'] or '?'} | skills: {', '.join(loads(r['skills'], [])[:8])} | {desc}")
    user = f"CANDIDATE PROFILE:\n{ctx.skills_text()}\n\nOPENINGS:\n" + "\n".join(lines)
    try:
        out, _ = await ctx.llm.complete(OpeningMatchBatch, system=prompts.OPENING_MATCH, user=ctx.llm.trim(user, 3500), task="opening_match",
                                        version=prompts.VERSIONS["opening_match"], stage="openings", entity_id=company_id, max_output_tokens=1500)
    except Exception as exc:
        log.warning("opening match for company %s: %s", company_id, exc)
        raise
    for m in out.matches:
        if 0 <= m.index < len(survivors):
            r = survivors[m.index]
            await ctx.db.execute(
                "UPDATE openings SET role_match=?, match_reasons=?, is_internship=?, is_remote=COALESCE(?, is_remote), updated_at=? WHERE id=?",
                (max(0.0, min(1.0, m.role_match)), m.reasons[:200], 1 if (m.is_internship or r["is_internship"]) else 0,
                 None if m.is_remote is None else (1 if m.is_remote else 0), now_iso(), r["id"]),
            )
