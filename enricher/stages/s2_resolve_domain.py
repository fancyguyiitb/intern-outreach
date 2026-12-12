"""Stage 2: company name -> domain (Clearbit -> guesses -> Brave), homepage name check, then -> openings."""
from __future__ import annotations

import logging

from ..context import Context
from ..queue import Job
from ..resolve.domain import DomainResolver
from .common import get_company, reject_company, update_company

log = logging.getLogger("enricher.resolve_stage")


async def run(ctx: Context, job: Job) -> None:
    c = await get_company(ctx, job.entity_id)
    if not c or c["status"] == "rejected":
        return
    if c["domain"]:
        await ctx.queue.enqueue("openings", "company", c["id"])
        return
    resolver = DomainResolver(ctx.settings, ctx.fetcher, ctx.search if getattr(ctx.search, "name", "null") != "null" else None)
    if resolver.search is not None and hasattr(resolver.search, "available") and not await resolver.search.available("resolve_domain"):
        resolver.search = None
    from .common import company_extra

    seed_dom = company_extra(c).get("notes", {}).get("seed_domain")
    res = None
    email_domain = None
    if seed_dom:
        # a named person's work address at this domain: check it before guessing. If its homepage is this
        # company's (possibly after a redirect, go-mmt.com -> makemytrip.com) the people's addresses live there.
        res = await resolver.check_homepage(c["name"], seed_dom)
        if res:
            res.method = "seed_hint"
            email_domain = seed_dom
    if res is None:
        res = await resolver.resolve(c["name"], website_hint=c.get("website"))
    notes = company_extra(c).get("notes", {})
    if res is None and company_extra(c).get("wanted") and seed_dom and notes.get("seed_votes", 0) >= 3 and notes.get("seed_agree", 0) >= 0.8:
        # wanted company, homepage did not confirm, but a named person's work address sits on this domain
        from ..verify.mx import lookup_mx
        from ..resolve.domain import Resolved

        mx = await lookup_mx(seed_dom)
        if mx.status == "ok":
            res = Resolved(seed_dom, f"https://{seed_dom}/", "sheet_email", 60, "work address of 3+ listed people; homepage name not confirmed")
            email_domain = seed_dom
    if res is None:
        await reject_company(ctx, c["id"], "no_domain")
        ctx.bump("resolve.no_domain")
        return
    # another company row may already own this domain (same company from two sources): merge into it
    other = await ctx.db.fetchone("SELECT id FROM companies WHERE domain=? AND id!=?", (res.domain, c["id"]))
    if other:
        if email_domain and email_domain != res.domain:
            await ctx.db.execute("UPDATE companies SET email_domain=COALESCE(email_domain, ?) WHERE id=?", (email_domain, other["id"]))
        await _merge(ctx, c["id"], other["id"])
        await ctx.queue.enqueue("openings", "company", other["id"])
        return
    fields = dict(domain=res.domain, website=res.website, status="resolved")
    if email_domain and email_domain != res.domain:
        fields["email_domain"] = email_domain
    await update_company(ctx, c["id"], **fields)
    ctx.bump(f"resolve.{res.method}")
    await ctx.queue.enqueue("openings", "company", c["id"])


async def _merge(ctx: Context, src: int, dst: int) -> None:
    """Move openings/sources/hints from the duplicate `src` to `dst`, then reject `src` as a duplicate."""
    from ..db import dumps, loads

    s = await get_company(ctx, src)
    d = await get_company(ctx, dst)
    if not s or not d:
        return
    sources = loads(d["sources"], []) + [x for x in loads(s["sources"], []) if x not in loads(d["sources"], [])]
    ex_d, ex_s = loads(d["extra"], {}), loads(s["extra"], {})
    hints = ex_d.get("people_hints", [])
    for h in ex_s.get("people_hints", []):
        if not any(x.get("full_name", "").lower() == h.get("full_name", "").lower() for x in hints):
            hints.append(h)
    ex_d["people_hints"] = hints
    notes = ex_d.get("notes", {})
    for k, v in ex_s.get("notes", {}).items():
        notes.setdefault(k, v)
    ex_d["notes"] = notes
    ex_d["india_only_source"] = ex_d.get("india_only_source") or ex_s.get("india_only_source")
    await update_company(ctx, dst, sources=dumps(sources), extra=dumps(ex_d))
    await ctx.db.execute("UPDATE OR IGNORE openings SET company_id=? WHERE company_id=?", (dst, src))
    await ctx.db.execute("DELETE FROM openings WHERE company_id=?", (src,))
    await update_company(ctx, src, status="rejected", reject_reason=f"duplicate_of:{dst}")
