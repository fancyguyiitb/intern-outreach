"""Hacker News 'Who is hiring?' comments that allow India-based or remote candidates.

Checked live 2026-12-11: GET https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&query=%22who%20is%20hiring%22
-> hits[{title, objectID}]; GET https://hn.algolia.com/api/v1/items/{id} -> {children:[{id, text, author, created_at, ...}]}.
Emails written in a post are published addresses (origin=published, source_url = the comment)."""
from __future__ import annotations

import logging
import re
from html import unescape

from ..extract.emails import extract_emails, is_free_mail, is_generic
from ..llm import prompts
from ..llm.schemas import HNPost
from ..net.denylist import DeniedURL
from ..net.fetcher import FetchError
from . import DiscoveredCompany

log = logging.getLogger("enricher.hn")
SEARCH = "https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&query=%22who%20is%20hiring%22&hitsPerPage=12"
ITEM = "https://hn.algolia.com/api/v1/items/{id}"

_INDIA = re.compile(r"\b(india|indian|bengaluru|bangalore|mumbai|delhi|gurgaon|gurugram|noida|hyderabad|pune|chennai|kolkata|ahmedabad|jaipur|kochi|remote)\b", re.I)
_TECH = re.compile(r"\b(engineer|developer|backend|software|ml|ai|machine learning|data|python|intern|internship|full.?stack|devops|platform)\b", re.I)
_EXCLUDE_REMOTE = re.compile(r"remote \((us|usa|u\.s\.|united states|eu|europe|uk|canada)[^)]*\)|us.?only|usa only|must be (located )?in the (us|usa|uk|eu)|north america only|eu only|europe only", re.I)


def _plain(html: str) -> str:
    text = re.sub(r"<p>", "\n", html or "")
    text = re.sub(r"<[^>]+>", " ", text)
    return unescape(re.sub(r"[ \t]+", " ", text)).strip()


async def discover(ctx) -> list[DiscoveredCompany]:
    try:
        data = await ctx.fetcher.get_json(SEARCH, robots=False, use_cache=False)
    except (FetchError, DeniedURL) as exc:
        log.warning("hn search unavailable: %s", exc)
        return []
    threads = [h for h in (data or {}).get("hits", []) if "who is hiring" in (h.get("title") or "").lower()]
    threads = threads[: ctx.settings.sources.hn_months]
    out: list[DiscoveredCompany] = []
    budget_left = ctx.settings.sources.hn_max_llm_comments
    for t in threads:
        tid = t.get("objectID")
        if not tid:
            continue
        try:
            item = await ctx.fetcher.get_json(ITEM.format(id=tid), robots=False, use_cache=False)
        except (FetchError, DeniedURL) as exc:
            log.warning("hn thread %s unavailable: %s", tid, exc)
            continue
        for ch in (item or {}).get("children", []):
            text = _plain(ch.get("text") or "")
            if len(text) < 60 or not _INDIA.search(text) or not _TECH.search(text) or _EXCLUDE_REMOTE.search(text):
                continue
            url = f"https://news.ycombinator.com/item?id={ch.get('id')}"
            if await ctx.db.fetchone("SELECT 1 FROM source_items WHERE url=?", (url,)):
                continue
            if budget_left <= 0:
                break
            budget_left -= 1
            try:
                post, _ = await ctx.llm.complete(HNPost, system=prompts.HN_POST, user=ctx.llm.trim(text, 1200), task="hn_post",
                                                 version=prompts.VERSIONS["hn_post"], stage="discover", max_output_tokens=600)
            except Exception as exc:
                log.warning("hn post %s: %s", url, exc)
                continue
            from ..db import now_iso

            await ctx.db.execute("INSERT OR REPLACE INTO source_items(url,source,processed_at,note) VALUES(?,?,?,?)",
                                 (url, "hn", now_iso(), post.company or ""))
            if not post.company or not post.is_india_or_remote:
                continue
            dc = DiscoveredCompany(name=post.company.strip(), source="hn_hiring", source_url=url, website=post.website or None,
                                   notes={"roles": post.roles[:6], "location": post.location, "one_line": f"HN: {', '.join(post.roles[:3])}"})
            if post.contact_name and len(post.contact_name.split()) >= 2:
                dc.people_hints.append({"full_name": post.contact_name, "title": post.contact_title or "Hiring contact", "source_url": url})
            # emails exactly as written in the post (regex over the raw text, not the model's copy)
            for fe in extract_emails(ch.get("text") or ""):
                e = fe.email
                if is_free_mail(e):
                    continue  # never collect personal free-mail addresses
                dc.known_emails.append({"email": e, "full_name": post.contact_name if not is_generic(e) else None,
                                        "source_url": url, "kind": "generic" if is_generic(e) else "personal", "published": True})
            if post.roles:
                dc.opening = {"title": post.roles[0][:120], "location": post.location, "url": url, "skills": [], "stipend": None,
                              "posted_at": ch.get("created_at"), "is_internship": any("intern" in r.lower() for r in post.roles),
                              "source": "hn"}
            out.append(dc)
    log.info("hn_hiring: %d threads -> %d companies", len(threads), len(out))
    return out
