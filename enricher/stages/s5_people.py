"""Stage 5: find as many relevant people per company as possible (profile.max_contacts_per_company).

Sources, cheapest first, all of them tried (no early stop until the cap):
1. people already known: my sheet (inserted at discovery), funding articles, HN posters
2. the company's own pages: homepage links + common paths + sitemap URLs that look like
   team / leadership / about / management / newsroom / press pages. Rules first
   (schema.org Person, "name / title" blocks); the LLM reads a page only when rules find < 2 people
3. search snippets (DuckDuckGo HTML or Brave): newsroom and news pages naming leaders. LinkedIn and
   people-data brokers are dropped before parsing; every person keeps the URL that named them.
Only role buckets in profile.contact_targets for the company type are kept (sheet people always are)."""
from __future__ import annotations

import hashlib
import logging
import re
from urllib.parse import urlparse

from ..context import Context
from ..db import now_iso
from ..extract.emails import extract_emails, is_generic
from ..extract.names import bucket_for_title, parse_name, plausible_person_name, title_elsewhere
from ..extract.people_rules import extract_people
from ..extract.text import links, same_site, visible_text
from ..llm import prompts
from ..llm.schemas import PeopleExtraction
from ..net.denylist import DeniedURL, registrable_domain
from ..net.fetcher import FetchError
from ..queue import Job
from .common import company_extra, get_company, update_company, upsert_person

log = logging.getLogger("enricher.people")

TEAM_PATHS = ("/team", "/about", "/about-us", "/our-team", "/leadership", "/people", "/company", "/founders", "/who-we-are",
              "/management", "/leadership-team", "/about/leadership", "/company/leadership", "/newsroom", "/press")
_TEAM_WORDS = re.compile(r"team|about|leadership|people|founders|who-we-are|management|board|newsroom|press|our-story|executive", re.I)
_PERSONISH = re.compile(r"founder|cto|ceo|head|director|engineer|lead|manager|officer|vp|president|recruit|talent|hr\b", re.I)
BUCKET_RANK = {"founder": 0, "cto": 1, "eng_head": 2, "eng_manager": 3, "tech_lead": 4, "recruiter": 5, "other": 6}


async def _adder(ctx: Context, c: dict):
    """A closure that stores people up to the per-company cap and counts the new ones."""
    targets = ctx.profile.targets_for(c["company_type"] or "unknown")
    cap = max(1, ctx.profile.max_contacts_per_company)
    state = {"have": int(await ctx.db.scalar("SELECT COUNT(*) FROM people WHERE company_id=?", (c["id"],), 0)), "added": 0}

    async def add(full_name: str, title: str | None, bucket: str, source_url: str, evidence: str, conf: float, origin: str) -> None:
        if state["have"] >= cap or not source_url or bucket not in targets:
            return
        n = parse_name(full_name)
        if not n.ok or len(full_name.strip()) < 4 or not plausible_person_name(full_name, c["name"]):
            return
        if title_elsewhere(title, c["name"]):
            return  # investor / board member / someone else's executive listed on this company's page
        exists = await ctx.db.fetchone("SELECT 1 FROM people WHERE company_id=? AND lower(first_name)=? AND COALESCE(lower(last_name),'')=?",
                                       (c["id"], n.first, n.last))
        pid = await upsert_person(ctx, c["id"], full_name, title, bucket, source_url, evidence=evidence, confidence=conf, origin=origin)
        if pid and not exists:
            state["added"] += 1
            state["have"] += 1

    return add, state, cap


async def run(ctx: Context, job: Job) -> None:
    """Company pages only (fast, parallel). Web search is a separate stage with its own agent."""
    c = await get_company(ctx, job.entity_id)
    if not c or c["status"] == "rejected" or not c["domain"]:
        return
    add, state, cap = await _adder(ctx, c)
    for h in company_extra(c).get("people_hints", []):
        title = h.get("title") or ""
        await add(h.get("full_name", ""), title, bucket_for_title(title) if title else "founder", h.get("source_url") or "",
                  "named by source", 0.7, "source_hint")
    if state["have"] < cap:
        await _from_site(ctx, c, add, lambda: state["have"] >= cap)
    await update_company(ctx, c["id"], people_checked_at=now_iso())
    ctx.bump("people.found", state["added"])
    await ctx.queue.enqueue("patterns", "company", c["id"], priority=job.priority, force=True)
    non_sheet = int(await ctx.db.scalar("SELECT COUNT(*) FROM people WHERE company_id=? AND COALESCE(origin,'') != 'sheet'", (c["id"],), 0))
    if state["have"] < cap and non_sheet < ctx.settings.search.people_search_below and getattr(ctx.search, "name", "null") != "null":
        await ctx.queue.enqueue("people_search", "company", c["id"], priority=job.priority)


async def run_search(ctx: Context, job: Job) -> None:
    """Search snippets for companies whose own site named few people; then re-run patterns if anyone new."""
    c = await get_company(ctx, job.entity_id)
    if not c or c["status"] == "rejected" or not c["domain"]:
        return
    if hasattr(ctx.search, "available") and not await ctx.search.available("people"):
        # daily search budget used: try again tomorrow, without counting an attempt
        from datetime import timedelta

        from ..db import utcnow

        await ctx.queue.release(job, run_after=utcnow() + timedelta(hours=6))
        return
    add, state, cap = await _adder(ctx, c)
    await _from_search(ctx, c, add)
    ctx.bump("people_search.found", state["added"])
    if state["added"]:
        await ctx.queue.enqueue("patterns", "company", c["id"], priority=job.priority, force=True)


async def _candidate_pages(ctx: Context, c: dict, home: str | None, base: str) -> list[str]:
    domain = c["domain"]
    cands: list[str] = []
    if home:
        for href, text in links(home, base):
            path = href.split(domain, 1)[-1]
            if same_site(href, domain) and (_TEAM_WORDS.search(path) or _TEAM_WORDS.search(text or "")):
                cands.append(href)
    # Common Crawl's URL index: real team / leadership / about pages on this domain, without a web search
    try:
        from ..search.commoncrawl import domain_pages

        cands = (await domain_pages(ctx, registrable_domain(domain), limit=10)) + cands
    except Exception as exc:
        log.debug("common crawl %s: %s", domain, exc)
    cands += [f"https://{domain}{p}" for p in TEAM_PATHS]
    # sitemap: leadership / team / newsroom pages the homepage does not link to
    try:
        r = await ctx.fetcher.get(f"https://{domain}/sitemap.xml", kind="xml", max_bytes=3_000_000)
        if r.ok:
            for u in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", r.text)[:5000]:
                path = urlparse(u).path.lower()
                if same_site(u, domain) and re.search(r"(team|leadership|management|founders|our-people|board|about)", path) and path.count("/") <= 3:
                    cands.append(u)
    except (FetchError, DeniedURL):
        pass
    out, seen = [], set()
    for u in cands:
        k = u.rstrip("/").lower()
        if k not in seen:
            seen.add(k)
            out.append(u)
    return out


async def _from_site(ctx: Context, c: dict, add, full) -> None:
    base = c.get("website") or f"https://{c['domain']}/"
    home = await ctx.fetcher.get_text(base)
    if home:
        await _record_site_emails(ctx, c, home, base)
        for p in extract_people(home):
            b = bucket_for_title(p.title)
            await add(p.full_name, p.title, b, base, p.evidence, 0.75, "site")
    seen_text = {hashlib.sha1(visible_text(home)[:4000].encode("utf-8", "replace")).hexdigest()} if home else set()
    pages = 0
    for u in await _candidate_pages(ctx, c, home, base):
        if pages >= ctx.settings.people.max_pages_per_company or full():
            break
        try:
            r = await ctx.fetcher.get(u, kind="html")
        except (FetchError, DeniedURL):
            continue
        if not r.ok or len(r.body) < 800:
            continue
        if await _extract_page(ctx, c, r.final_url, r.text, add, seen_text, origin="site"):
            pages += 1


async def _extract_page(ctx: Context, c: dict, url: str, html: str, add, seen_text: set, *, origin: str) -> bool:
    """People on one page: rules first, the LLM only if rules found < 2 and the page mentions roles.
    Returns False for a soft 404 (a page we already saw)."""
    text = visible_text(html)
    if len(text) < 200:
        from ..net.render import looks_like_spa

        if looks_like_spa(html):
            try:
                html = await ctx.renderer.render(url)
                text = visible_text(html)
            except Exception as exc:
                log.debug("render %s: %s", url, exc)
    digest = hashlib.sha1(text[:4000].encode("utf-8", "replace")).hexdigest()
    if digest in seen_text:
        return False
    seen_text.add(digest)
    await _record_site_emails(ctx, c, html, url)
    found = extract_people(html)
    for p in found:
        await add(p.full_name, p.title, bucket_for_title(p.title), url, p.evidence, 0.8, origin)
    if len(found) >= 2 or not _PERSONISH.search(text):
        return True
    try:
        out, _ = await ctx.llm.complete(PeopleExtraction, system=prompts.PEOPLE + prompts.PEOPLE_COMPANY.format(company=c["name"]),
                                        user=ctx.llm.trim(text, 3000), task="people",
                                        version=prompts.VERSIONS["people"], stage="people", entity_id=c["id"], max_output_tokens=1500)
    except Exception as exc:
        log.warning("people extraction %s: %s", url, exc)
        return True
    for p in out.people:
        await add(p.full_name, p.title, _bucket(p.title, p.role_bucket), url, p.evidence, 0.8, origin)
    return True


async def _record_site_emails(ctx: Context, c: dict, html: str, url: str) -> None:
    ts = now_iso()
    doms = {registrable_domain(c["domain"])} | ({registrable_domain(c["email_domain"])} if c.get("email_domain") else set())
    for dom in doms:
        for fe in extract_emails(html, dom):
            await ctx.db.execute(
                "INSERT OR IGNORE INTO known_emails(email,domain,full_name,kind,source,source_url,fetched_at) VALUES(?,?,?,?,?,?,?)",
                (fe.email, registrable_domain(fe.email.rsplit("@", 1)[-1]), None, "generic" if is_generic(fe.email) else "personal", "site", url[:1000], ts),
            )


def _bucket(title: str | None, llm_bucket: str) -> str:
    """Title rules decide; the LLM's bucket is used only when the title matched no rule and is not a
    clearly non-target role (media, marketing, sales, finance, ...)."""
    from ..extract.names import NON_TARGET

    rb = bucket_for_title(title)
    if rb != "other":
        return rb
    if title and NON_TARGET.search(title):
        return "other"
    return llm_bucket


def _queries(c: dict) -> list[str]:
    """Plain queries: DuckDuckGo's HTML page returns nothing for several quoted phrases joined with OR
    (checked 2026-12-12). The first query usually surfaces the company's own leadership page."""
    n = re.sub(r"\s+", " ", c["name"]).strip()
    ctype = c.get("company_type") or "unknown"
    if ctype in ("startup", "unknown"):
        return [f"{n} founder CTO", f"{n} leadership team", f"{n} head of engineering", f"{n} talent acquisition"]
    return [f"{n} leadership team", f"{n} head of engineering", f"{n} engineering manager", f"{n} talent acquisition head"]


async def _from_search(ctx: Context, c: dict, add) -> None:
    if getattr(ctx.search, "name", "null") == "null":
        return
    own = {registrable_domain(c["domain"])} | ({registrable_domain(c["email_domain"])} if c.get("email_domain") else set())
    fetched: set[str] = set()
    seen_text: set[str] = set()
    for q in _queries(c)[: ctx.settings.search.queries_per_company]:
        try:
            hits = await ctx.search.search(q, count=8, stage="people")
        except Exception as exc:
            log.warning("search %r: %s", q, exc)
            return
        if not hits:
            continue
        # the company's own pages in the results (leadership / about / team): read them like the site pass does
        for h in hits:
            if registrable_domain(h.url) in own and h.url not in fetched and len(fetched) < 3:
                fetched.add(h.url)
                try:
                    r = await ctx.fetcher.get(h.url, kind="html")
                except (FetchError, DeniedURL):
                    continue
                if r.ok and len(r.body) > 800:
                    await _extract_page(ctx, c, r.final_url, r.text, add, seen_text, origin="site")
        hits = [h for h in hits if registrable_domain(h.url) not in own]
        if not hits:
            continue
        text = "\n".join(f"[{i}] {h.title} :: {h.snippet}" for i, h in enumerate(hits))
        try:
            out, _ = await ctx.llm.complete(
                PeopleExtraction, system=prompts.PEOPLE + prompts.PEOPLE_COMPANY.format(company=c["name"]),
                user=ctx.llm.trim(text, 1800), task="people", version=prompts.VERSIONS["people"], stage="people", entity_id=c["id"], max_output_tokens=1000)
        except Exception as exc:
            log.warning("people from snippets: %s", exc)
            return
        for p in out.people:
            first = (p.full_name.split() or [""])[0].lower()
            src = next((h.url for h in hits if first and first in (h.title + " " + h.snippet).lower()), None)
            if not src or ctx.denylist.discard_search_result(src):
                continue
            await add(p.full_name, p.title, _bucket(p.title, p.role_bucket), src, p.evidence, 0.6, "search")


async def revalidate(ctx: Context) -> dict:
    """Re-apply the current name/title/source rules to people found on sites and in search (sheet people are
    yours and are kept). Failing people are removed and their contacts invalidated; the next CSV write
    withdraws any of them that were already in the verified sheet."""
    from ..extract.names import NON_TARGET  # noqa: F401  (rules live in extract.names)

    removed = contacts = 0
    rows = await ctx.db.fetchall(
        "SELECT p.id, p.full_name, p.title, p.source_url, p.role_bucket, c.name AS company FROM people p JOIN companies c ON c.id=p.company_id "
        "WHERE COALESCE(p.origin,'') IN ('site','search','source_hint')")
    for r in rows:
        why = None
        if not plausible_person_name(r["full_name"], r["company"]):
            why = "not a person's name"
        elif title_elsewhere(r["title"], r["company"]):
            why = "title belongs to another organisation / past role / board"
        elif r["source_url"].startswith("http") and ctx.denylist.discard_search_result(r["source_url"]):
            why = "source is a people-data aggregator"
        elif bucket_for_title(r["title"]) == "other" and r["role_bucket"] != "other" and r["title"]:
            from ..extract.names import NON_TARGET as NT

            if NT.search(r["title"]):
                why = "non-target role"
        if not why:
            continue
        ts = now_iso()
        n = await ctx.db.execute(
            "UPDATE contacts SET state='invalid', evidence_level='L6', evidence_detail=?, verify_result='removed', canary=NULL, updated_at=? "
            "WHERE person_id=? AND state != 'suppressed'", (f"person removed: {why}", ts, r["id"]))
        contacts += n or 0
        await ctx.db.execute("UPDATE contacts SET person_id=NULL WHERE person_id=?", (r["id"],))
        await ctx.db.execute("DELETE FROM people WHERE id=?", (r["id"],))
        removed += 1
        log.info("revalidate: removed %s (%s) at %s: %s", r["full_name"], r["title"], r["company"], why)
    return {"people_checked": len(rows), "people_removed": removed, "contacts_invalidated": contacts}
