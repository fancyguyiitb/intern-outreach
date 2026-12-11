"""Stage 5: who to email. Cheapest source first, stop when the targets for this company type are filled:
1. hints already known (funding articles, HN posters)  2. company site: team/about/leadership pages (LLM)
3. search snippets (Brave, never LinkedIn)  -> people rows (every one with a source_url) -> patterns."""
from __future__ import annotations

import logging
import re
from urllib.parse import urljoin

from ..context import Context
from ..db import now_iso
from ..extract.emails import extract_emails, is_generic
from ..extract.names import bucket_for_title, parse_name
import hashlib

from ..extract.text import links, main_text, same_site, visible_text
from ..llm import prompts
from ..llm.schemas import PeopleExtraction
from ..net.denylist import DeniedURL
from ..net.fetcher import FetchError
from ..queue import Job
from .common import company_extra, get_company, update_company

log = logging.getLogger("enricher.people")

TEAM_PATHS = ("/team", "/about", "/about-us", "/our-team", "/leadership", "/people", "/company", "/founders", "/who-we-are", "/management")
_TEAM_WORDS = re.compile(r"team|about|leadership|people|founders|who-we-are|management|company", re.I)
BUCKET_RANK = {"founder": 0, "cto": 1, "eng_head": 2, "eng_manager": 3, "tech_lead": 4, "recruiter": 5, "other": 6}


async def run(ctx: Context, job: Job) -> None:
    c = await get_company(ctx, job.entity_id)
    if not c or c["status"] == "rejected" or not c["domain"]:
        return
    targets = ctx.profile.targets_for(c["company_type"] or "unknown")
    want = ctx.profile.max_contacts_per_company
    found: dict[str, dict] = {}

    def add(full_name: str, title: str | None, bucket: str, source_url: str, evidence: str, conf: float) -> None:
        name = parse_name(full_name)
        if not name.ok or len(full_name.strip()) < 4 or not source_url:
            return
        if bucket not in targets and bucket != "recruiter":
            return
        key = f"{name.first} {name.last}".strip()
        cur = found.get(key)
        if cur is None or conf > cur["confidence"]:
            found[key] = {"full_name": full_name.strip()[:120], "first": name.first, "last": name.last, "title": (title or "")[:120],
                          "bucket": bucket, "source_url": source_url[:1000], "evidence": (evidence or "")[:300], "confidence": conf}

    def filled() -> bool:
        good = [p for p in found.values() if p["bucket"] in targets]
        return len(good) >= want

    # 1. hints we already have
    for h in company_extra(c).get("people_hints", []):
        title = h.get("title") or ""
        bucket = bucket_for_title(title) if title else "founder"
        add(h.get("full_name", ""), title, bucket, h.get("source_url") or "", "named by source", 0.7)
    # 2. the company's own pages
    if not filled():
        await _from_site(ctx, c, add, filled)
    # 3. search snippets
    if not filled() and getattr(ctx.search, "name", "null") != "null":
        await _from_search(ctx, c, add)

    ts = now_iso()
    ranked = sorted(found.values(), key=lambda p: (BUCKET_RANK.get(p["bucket"], 9) if p["bucket"] in targets else 50 + BUCKET_RANK.get(p["bucket"], 9), -p["confidence"]))
    kept = [p for p in ranked if p["bucket"] in targets][:want] or [p for p in ranked if p["bucket"] == "recruiter"][:1]
    for p in kept:
        await ctx.db.execute(
            "INSERT INTO people(company_id,full_name,first_name,last_name,title,role_bucket,source_url,evidence,confidence,fetched_at,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(company_id,full_name) DO UPDATE SET title=COALESCE(NULLIF(excluded.title,''),people.title), "
            "role_bucket=excluded.role_bucket, source_url=excluded.source_url, evidence=excluded.evidence, confidence=MAX(excluded.confidence,people.confidence), updated_at=excluded.updated_at",
            (c["id"], p["full_name"], p["first"], p["last"], p["title"], p["bucket"], p["source_url"], p["evidence"], p["confidence"], ts, ts, ts),
        )
    await update_company(ctx, c["id"], people_checked_at=ts)
    ctx.bump("people.found", len(kept))
    await ctx.queue.enqueue("patterns", "company", c["id"], priority=job.priority)


async def _from_site(ctx: Context, c: dict, add, filled) -> None:
    domain = c["domain"]
    base = c.get("website") or f"https://{domain}/"
    home = await ctx.fetcher.get_text(base)
    cands: list[str] = []
    if home:
        for href, text in links(home, base):
            if same_site(href, domain) and (_TEAM_WORDS.search(href.split(domain, 1)[-1]) or _TEAM_WORDS.search(text or "")):
                cands.append(href)
        # published addresses on the homepage count as evidence too
        await _record_site_emails(ctx, c, home, base)
    cands += [f"https://{domain}{p}" for p in TEAM_PATHS]
    seen: set[str] = set()
    seen_text: set[str] = {hashlib.sha1(visible_text(home)[:4000].encode("utf-8", "replace")).hexdigest()} if home else set()
    pages = 0
    for u in cands:
        key = u.rstrip("/").lower()
        if key in seen or pages >= 5 or filled():
            continue
        seen.add(key)
        try:
            r = await ctx.fetcher.get(u, kind="html")
        except (FetchError, DeniedURL):
            continue
        if not r.ok or len(r.body) < 800:
            continue
        html = r.text
        # team cards are short list items that "main text" extractors drop as boilerplate: use all visible text
        text = visible_text(html)
        if len(text) < 200:
            from ..net.render import looks_like_spa

            if looks_like_spa(html):
                try:
                    html = await ctx.renderer.render(r.final_url)
                    text = visible_text(html)
                except Exception as exc:
                    log.debug("render %s: %s", r.final_url, exc)
        digest = hashlib.sha1(text[:4000].encode("utf-8", "replace")).hexdigest()
        if digest in seen_text:
            continue  # soft 404: the site answered with the same page again (usually the homepage)
        seen_text.add(digest)
        pages += 1
        await _record_site_emails(ctx, c, html, r.final_url)
        if not re.search(r"founder|cto|head|director|engineer|lead|manager|team|ceo|officer", text, re.I):
            continue
        try:
            out, _ = await ctx.llm.complete(PeopleExtraction, system=prompts.PEOPLE, user=ctx.llm.trim(text, 3000), task="people",
                                            version=prompts.VERSIONS["people"], stage="people", entity_id=c["id"], max_output_tokens=1200)
        except Exception as exc:
            log.warning("people extraction %s: %s", r.final_url, exc)
            continue
        for p in out.people:
            rule_bucket = bucket_for_title(p.title)
            bucket = rule_bucket if rule_bucket != "other" else p.role_bucket
            add(p.full_name, p.title, bucket, r.final_url, p.evidence, 0.8)


async def _record_site_emails(ctx: Context, c: dict, html: str, url: str) -> None:
    ts = now_iso()
    for fe in extract_emails(html, c["domain"]):
        await ctx.db.execute(
            "INSERT OR IGNORE INTO known_emails(email,domain,full_name,kind,source,source_url,fetched_at) VALUES(?,?,?,?,?,?,?)",
            (fe.email, c["domain"], None, "generic" if is_generic(fe.email) else "personal", "site", url[:1000], ts),
        )


async def _from_search(ctx: Context, c: dict, add) -> None:
    name = c["name"]
    queries = [f'"{name}" founder OR "co-founder" OR CTO', f'"{name}" "head of engineering" OR "VP engineering" OR "engineering manager"']
    for q in queries[:2]:
        try:
            hits = await ctx.search.search(q, count=6, stage="people")
        except Exception as exc:
            log.warning("search %r: %s", q, exc)
            return
        if not hits:
            continue
        text = "\n".join(f"- {h.title} :: {h.snippet} ({h.url})" for h in hits)
        try:
            out, _ = await ctx.llm.complete(PeopleExtraction, system=prompts.PEOPLE + f" The company is {name}. Only include people who work at {name}.",
                                            user=ctx.llm.trim(text, 1500), task="people", version=prompts.VERSIONS["people"], stage="people",
                                            entity_id=c["id"], max_output_tokens=800)
        except Exception as exc:
            log.warning("people from snippets: %s", exc)
            return
        for p in out.people:
            # source_url must be the search hit that mentioned the person, never a social profile
            src = next((h.url for h in hits if p.full_name.split()[0].lower() in (h.title + h.snippet).lower()), None)
            if not src or ctx.denylist.discard_search_result(src):
                continue
            rule_bucket = bucket_for_title(p.title)
            add(p.full_name, p.title, rule_bucket if rule_bucket != "other" else p.role_bucket, src, p.evidence, 0.55)
