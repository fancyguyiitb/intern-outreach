"""Stage 6: all address evidence at the domain (sheet, Company_DB, site pages, HN, tracker deliveries)
-> domain format (verify/proof.domain_evidence) -> one candidate address per person -> verify jobs.

Per person, in order: an address the person/company published (L1 candidate), the work address listed
for them in my sheet (checked against the format), else the domain format applied to their name. With
no format known, up to smtp.max_candidates_per_person prior guesses are kept (L6: never exported, but
the verify agent can still prove one by SMTP when port 25 is reachable)."""
from __future__ import annotations

import logging

from ..context import Context
from ..db import now_iso
from ..extract.emails import extract_emails, is_generic
from ..extract.names import ParsedName, apply_template, candidates
from ..net.denylist import DeniedURL, registrable_domain
from ..net.fetcher import FetchError
from ..queue import Job
from ..verify.proof import domain_evidence, store_evidence
from .common import get_company

log = logging.getLogger("enricher.patterns")

GENERIC_HIRING = ("careers", "hr", "jobs", "hiring")
PUBLISHED_GENERIC_OK = ("careers", "career", "hiring", "founders", "jobs", "hr", "talent", "recruit", "recruitment", "people", "join",
                        "internship", "internships", "campus")


async def run(ctx: Context, job: Job) -> None:
    c = await get_company(ctx, job.entity_id)
    if not c or c["status"] == "rejected" or not c["domain"]:
        return
    domain = registrable_domain(c.get("email_domain") or c["domain"])
    await _collect_more_known(ctx, c, domain)
    ev = await domain_evidence(ctx, domain)
    changed = await store_evidence(ctx, ev)
    people = [dict(r) for r in await ctx.db.fetchall("SELECT * FROM people WHERE company_id=? ORDER BY confidence DESC, id", (c["id"],))]
    made = 0
    for p in people:
        name = ParsedName(p["first_name"] or "", p["last_name"] or "", ())
        if p.get("published_email"):
            made += await add_contact(ctx, c, p, p["published_email"], "person", "published", p["source_url"], None, 0.95)
            continue
        sheet_email = (p.get("sheet_email") or "").lower()
        if sheet_email and registrable_domain(sheet_email.rsplit("@", 1)[-1]) == domain:
            made += await add_contact(ctx, c, p, sheet_email, "person", "seed_db", p["source_url"], None, 0.8)
            # if the sheet address is off the proven format, also offer the format's address for this person
            if not (ev.proven and ev.pattern and apply_template(ev.pattern, name) == sheet_email.split("@")[0]):
                if ev.proven and ev.pattern and apply_template(ev.pattern, name):
                    made += await add_contact(ctx, c, p, f"{apply_template(ev.pattern, name)}@{domain}", "person", "pattern_guess",
                                              p["source_url"], ev.pattern, ev.agreement)
            continue
        if not name.ok:
            continue
        if ev.pattern and ev.bounced <= ev.delivered:
            local = apply_template(ev.pattern, name)
            if local:
                made += await add_contact(ctx, c, p, f"{local}@{domain}", "person", "pattern_guess", p["source_url"], ev.pattern,
                                          ev.agreement if ev.proven else min(ev.agreement, 0.5))
                continue
        for email, tpl, econf in candidates(name, domain, pattern=None, pattern_confidence=0.0, company_type=c["company_type"],
                                            max_candidates=ctx.settings.smtp.max_candidates_per_person):
            made += await add_contact(ctx, c, p, email, "person", "pattern_guess", p["source_url"], tpl, econf)
    # hiring inboxes the company published on its own site (or in an HN post)
    for r in await ctx.db.fetchall("SELECT email, source_url FROM known_emails WHERE domain=? AND kind='generic' AND source IN ('site','hn','contacts_sheet')", (domain,)):
        local = r["email"].split("@", 1)[0]
        if any(local.startswith(g) for g in PUBLISHED_GENERIC_OK):
            origin = "published" if (r["source_url"] or "").startswith("http") else "seed_db"
            made += await add_contact(ctx, c, None, r["email"], "published_generic", origin, r["source_url"], None, 0.9)
    if not people and ctx.settings.scoring.guess_generic_hiring_addresses:
        for g in GENERIC_HIRING:
            made += await add_contact(ctx, c, None, f"{g}@{domain}", "published_generic", "pattern_guess", f"https://{domain}/", "generic", 0.2)
    if changed:
        # the domain's verdict moved (new examples, a delivery, a bounce): re-check every open contact there
        rows = await ctx.db.fetchall("SELECT id FROM contacts WHERE company_id=? AND state IN ('parked','ready','candidate')", (c["id"],))
        for r in rows:
            await ctx.queue.enqueue("verify", "contact", r["id"], force=True, priority=job.priority)
    ctx.bump("patterns.contacts", made)


async def _collect_more_known(ctx: Context, c: dict, domain: str) -> None:
    """contact/press pages + security.txt (addresses published by the company itself)."""
    ts = now_iso()
    for path in ("/contact", "/contact-us", "/careers", "/press", "/.well-known/security.txt"):
        url = f"https://{c['domain']}{path}"
        try:
            r = await ctx.fetcher.get(url, kind="any")
        except (FetchError, DeniedURL):
            continue
        if not r.ok:
            continue
        for fe in extract_emails(r.text, domain):
            await ctx.db.execute(
                "INSERT OR IGNORE INTO known_emails(email,domain,full_name,kind,source,source_url,fetched_at) VALUES(?,?,?,?,?,?,?)",
                (fe.email, domain, None, "generic" if is_generic(fe.email) else "personal", "site" if "security" not in path else "security_txt",
                 r.final_url, ts))


async def add_contact(ctx: Context, c: dict, person: dict | None, email: str, ctype: str, origin: str, origin_url: str | None,
                      pattern: str | None, econf: float) -> int:
    email = email.lower().strip()
    if await ctx.db.fetchone("SELECT 1 FROM suppression WHERE email_or_domain IN (?, ?)", (email, email.rsplit("@", 1)[-1])):
        return 0
    ts = now_iso()
    row = await ctx.db.execute_returning(
        "INSERT INTO contacts(person_id,company_id,email,contact_type,origin,origin_url,pattern,email_confidence,state,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,'candidate',?,?) ON CONFLICT(email) DO NOTHING RETURNING id",
        (person["id"] if person else None, c["id"], email, ctype, origin, origin_url, pattern, econf, ts, ts),
    )
    if row is None:
        return 0
    prio = int((c.get("company_score") or 0.5) * 10) + (3 if origin == "published" else 0) - (2 if ctype == "published_generic" else 0)
    await ctx.queue.enqueue("verify", "contact", row["id"], priority=prio)
    return 1
