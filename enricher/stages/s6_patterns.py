"""Stage 6: known addresses at the domain -> email pattern -> candidate addresses per person -> verify jobs."""
from __future__ import annotations

import logging

from ..context import Context
from ..db import dumps, loads, now_iso
from ..extract.emails import extract_emails, is_generic
from ..extract.names import ParsedName, candidates, infer_pattern, shape_pattern
from ..net.denylist import DeniedURL
from ..net.fetcher import FetchError
from ..queue import Job
from .common import get_company

log = logging.getLogger("enricher.patterns")

GENERIC_HIRING = ("careers", "hr", "jobs", "hiring")
PUBLISHED_GENERIC_OK = ("careers", "hiring", "founders", "jobs", "hr", "talent", "recruit", "recruitment", "people", "work", "join")


async def run(ctx: Context, job: Job) -> None:
    c = await get_company(ctx, job.entity_id)
    if not c or c["status"] == "rejected" or not c["domain"]:
        return
    domain = c["domain"]
    await _collect_more_known(ctx, c)
    pattern, conf = await infer_for_domain(ctx, domain)
    people = [dict(r) for r in await ctx.db.fetchall("SELECT * FROM people WHERE company_id=? ORDER BY confidence DESC", (c["id"],))]
    ts = now_iso()
    made = 0
    for p in people:
        if p.get("published_email"):
            made += await _add_contact(ctx, c, p, p["published_email"], "person", "published", p["source_url"], None, 0.95)
            continue
        name = ParsedName(p["first_name"] or "", p["last_name"] or "", ())
        if not name.ok:
            continue
        for email, tpl, econf in candidates(name, domain, pattern=pattern, pattern_confidence=conf, company_type=c["company_type"],
                                            max_candidates=ctx.settings.smtp.max_candidates_per_person):
            made += await _add_contact(ctx, c, p, email, "person", "pattern_guess", p["source_url"], tpl, econf)
    # published generic hiring inboxes on the company's own site (lower-priority fallback)
    rows = await ctx.db.fetchall("SELECT email, source_url FROM known_emails WHERE domain=? AND kind='generic' AND source IN ('site','hn')", (domain,))
    for r in rows:
        local = r["email"].split("@", 1)[0]
        if any(local.startswith(g) for g in PUBLISHED_GENERIC_OK):
            made += await _add_contact(ctx, c, None, r["email"], "published_generic", "published", r["source_url"], None, 0.9)
    if not people and ctx.settings.scoring.guess_generic_hiring_addresses:
        for g in GENERIC_HIRING:
            made += await _add_contact(ctx, c, None, f"{g}@{domain}", "published_generic", "pattern_guess", f"https://{domain}/", "generic", 0.2)
    ctx.bump("patterns.contacts", made)


async def infer_for_domain(ctx: Context, domain: str) -> tuple[str | None, float]:
    rows = await ctx.db.fetchall("SELECT email, full_name, kind, source_url FROM known_emails WHERE domain=?", (domain,))
    personal = [r for r in rows if r["kind"] == "personal"]
    named = [(r["email"], r["full_name"]) for r in personal if r["full_name"]]
    pattern, conf, explained = infer_pattern(named) if named else (None, 0.0, 0)
    if pattern is None and personal:
        pattern = shape_pattern([r["email"].split("@", 1)[0] for r in personal])
        conf = 0.4 if pattern else 0.0
    ts = now_iso()
    evidence = [{"email": r["email"], "name": r["full_name"], "source_url": r["source_url"]} for r in personal[:20]]
    await ctx.db.execute(
        "INSERT INTO email_patterns(domain,pattern,confidence,evidence,created_at,updated_at) VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(domain) DO UPDATE SET pattern=excluded.pattern, confidence=excluded.confidence, evidence=excluded.evidence, updated_at=excluded.updated_at",
        (domain, pattern, conf, dumps(evidence), ts, ts),
    )
    return pattern, conf


async def _collect_more_known(ctx: Context, c: dict) -> None:
    """contact/press pages + security.txt, if the people stage did not already see them."""
    domain = c["domain"]
    ts = now_iso()
    for path in ("/contact", "/contact-us", "/press", "/.well-known/security.txt"):
        url = f"https://{domain}{path}"
        try:
            r = await ctx.fetcher.get(url, kind="any")
        except (FetchError, DeniedURL):
            continue
        if not r.ok:
            continue
        for fe in extract_emails(r.text, domain):
            await ctx.db.execute(
                "INSERT OR IGNORE INTO known_emails(email,domain,full_name,kind,source,source_url,fetched_at) VALUES(?,?,?,?,?,?,?)",
                (fe.email, domain, None, "generic" if is_generic(fe.email) else "personal", "site" if "security" not in path else "security_txt", r.final_url, ts),
            )


async def _add_contact(ctx: Context, c: dict, person: dict | None, email: str, ctype: str, origin: str, origin_url: str | None,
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
