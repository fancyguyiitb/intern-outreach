"""Stage 8 (per ready contact): priority, dedupe against the sender + suppression, re-verify when stale.
The CSV files themselves are written periodically by export/csv_writer.py from the DB."""
from __future__ import annotations

import logging
from datetime import timedelta

from ..context import Context
from ..db import now_iso, utcnow
from ..export.sender_adapter import SenderAdapter, norm_company, norm_person
from ..net.fetcher import days_ago
from ..queue import Job
from ..stages.s5_people import BUCKET_RANK

log = logging.getLogger("enricher.export_stage")


def contact_fit(bucket: str | None, targets: list[str]) -> float:
    if bucket in targets:
        return 1.0 - targets.index(bucket) / max(2, len(targets) + 1)
    if bucket == "recruiter":
        return 0.35
    return 0.2


async def compute_priority(ctx: Context, ct: dict, company: dict, person: dict | None) -> float:
    w = ctx.settings.scoring.priority_weights
    best = await ctx.db.scalar("SELECT MAX(role_match) FROM openings WHERE company_id=?", (company["id"],), 0.0) or 0.0
    targets = ctx.profile.targets_for(company.get("company_type") or "unknown")
    fit = contact_fit(person["role_bucket"] if person else None, targets) if ct["contact_type"] == "person" else 0.25
    econf = {"L4": 1.0, "L2": 0.95, "L1": 0.9, "L3": 0.8}.get(ct.get("evidence_level") or "", ct.get("email_confidence") or 0.3)
    return round(w.company_score * (company.get("company_score") or 0.0) + w.best_role_match * float(best) + w.contact_fit * fit + w.email_confidence * econf, 4)


async def run(ctx: Context, job: Job) -> None:
    row = await ctx.db.fetchone("SELECT * FROM contacts WHERE id=?", (job.entity_id,))
    if not row or row["state"] not in ("ready", "exported"):
        return
    ct = dict(row)
    company = dict(await ctx.db.fetchone("SELECT * FROM companies WHERE id=?", (ct["company_id"],)))
    person = await ctx.db.fetchone("SELECT * FROM people WHERE id=?", (ct["person_id"],)) if ct["person_id"] else None
    person = dict(person) if person else None
    adapter = SenderAdapter(ctx.settings)
    ts = now_iso()
    # suppression + sender dedupe
    if await ctx.db.fetchone("SELECT 1 FROM suppression WHERE email_or_domain IN (?,?)", (ct["email"], company["domain"])):
        await ctx.db.execute("UPDATE contacts SET state='suppressed', export_blocked='suppression', updated_at=? WHERE id=?", (ts, ct["id"]))
        return
    existing = adapter.existing_contacts()
    if ct["state"] == "exported":
        # already in my verified sheet, which the tracker imports: its presence in the sender is ours, not a duplicate
        prio = await compute_priority(ctx, ct, company, person)
        await ctx.db.execute("UPDATE contacts SET priority=?, updated_at=? WHERE id=?", (prio, ts, ct["id"]))
        return
    if ct["email"] in existing.emails:
        await ctx.db.execute("UPDATE contacts SET state='suppressed', export_blocked='already in sender', updated_at=? WHERE id=?", (ts, ct["id"]))
        ctx.bump("export.dup_sender")
        return
    if person and (person["full_name"].lower(), company["domain"]) in existing.name_domain:
        await ctx.db.execute("UPDATE contacts SET state='suppressed', export_blocked='same person already in sender', updated_at=? WHERE id=?", (ts, ct["id"]))
        ctx.bump("export.dup_sender")
        return
    if person and (norm_person(person["full_name"]), norm_company(company["name"])) in existing.contacted_name_company:
        await ctx.db.execute("UPDATE contacts SET state='suppressed', export_blocked='already emailed this person (another address)', updated_at=? WHERE id=?", (ts, ct["id"]))
        ctx.bump("export.dup_person")
        return
    if (ct.get("evidence_level") or "") not in ("L1", "L2", "L3", "L4"):
        return  # only proven contacts are exported
    # stale verification -> verify again before it can be exported
    age = days_ago(ct.get("verified_at"))
    if age is not None and age > ctx.settings.scoring.reverify_days and ct["origin"] != "published":
        await ctx.db.execute("UPDATE contacts SET state='candidate', updated_at=? WHERE id=?", (ts, ct["id"]))
        await ctx.queue.enqueue("verify", "contact", ct["id"], force=True, priority=job.priority)
        return
    prio = await compute_priority(ctx, ct, company, person)
    await ctx.db.execute("UPDATE contacts SET priority=?, export_blocked=NULL, updated_at=? WHERE id=?", (prio, ts, ct["id"]))
    ctx.bump("export.ready")
