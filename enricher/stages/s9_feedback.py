"""Feedback loop (periodic, not a queue job): bounces/replies from the sender correct the DB.
hard bounce -> contact invalid + suppression + pattern confidence down; 2 bounces at a domain ->
verifier_reliable=0 and its un-exported ready contacts are parked. reply/unsubscribe -> suppression."""
from __future__ import annotations

import logging

from ..context import Context
from ..db import now_iso
from ..export.sender_adapter import Event, SenderAdapter
from ..extract.emails import is_free_mail

log = logging.getLogger("enricher.feedback")


async def apply_event(ctx: Context, ev: Event) -> bool:
    """Returns True if the event was new."""
    ts = ev.ts or now_iso()
    inserted = await ctx.db.execute_returning(
        "INSERT INTO events(email,kind,ts,raw) VALUES(?,?,?,?) ON CONFLICT(email,kind,ts) DO NOTHING RETURNING id", (ev.email, ev.kind, ts, ev.raw[:500]))
    if inserted is None:
        return False
    now = now_iso()
    if ev.kind == "bounce":
        await ctx.db.execute("INSERT OR REPLACE INTO suppression(email_or_domain,reason,ts) VALUES(?,?,?)", (ev.email, f"bounce: {ev.raw[:120]}", now))
        ours = await ctx.db.fetchone("SELECT verify_result, origin FROM contacts WHERE email=?", (ev.email,))
        await ctx.db.execute("UPDATE contacts SET state='invalid', verify_result='invalid', verify_detail=?, updated_at=? WHERE email=?",
                             (f"bounced in sender: {ev.raw[:200]}", now, ev.email))
        domain = ev.email.rsplit("@", 1)[-1]
        # Only an address this tool itself marked valid says something about our verifier at that domain.
        # Bounces of addresses from the old sheets (never verified here) just go to suppression.
        if not ours or ours["verify_result"] != "valid" or is_free_mail(domain):
            return True
        row = await ctx.db.fetchone("SELECT * FROM email_patterns WHERE domain=?", (domain,))
        if row:
            bounces = (row["bounce_count"] or 0) + 1
            conf = max(0.0, (row["confidence"] or 0.0) - 0.25)
            unreliable = bounces >= 2
            await ctx.db.execute(
                "UPDATE email_patterns SET bounce_count=?, confidence=?, verifier_reliable=?, updated_at=? WHERE domain=?",
                (bounces, conf, 0 if unreliable else row["verifier_reliable"], now, domain))
            if unreliable:
                n = await ctx.db.execute(
                    "UPDATE contacts SET state='parked', verify_detail='domain unreliable after bounces', updated_at=? "
                    "WHERE state='ready' AND exported_at IS NULL AND email LIKE ?", (now, f"%@{domain}"))
                log.warning("domain %s marked unreliable after %d bounces of verified addresses; parked %s ready contact(s)", domain, bounces, n)
        else:
            await ctx.db.execute(
                "INSERT INTO email_patterns(domain,bounce_count,verifier_reliable,created_at,updated_at) VALUES(?,1,1,?,?)", (domain, now, now))
    elif ev.kind in ("reply", "unsubscribe", "status"):
        await ctx.db.execute("INSERT OR REPLACE INTO suppression(email_or_domain,reason,ts) VALUES(?,?,?)", (ev.email, f"{ev.kind}: {ev.raw[:120]}", now))
        await ctx.db.execute("UPDATE contacts SET state='suppressed', export_blocked=?, updated_at=? WHERE email=? AND state IN ('ready','parked','candidate')",
                             (f"sender {ev.kind}", now, ev.email))
    return True


async def run_feedback(ctx: Context) -> int:
    adapter = SenderAdapter(ctx.settings)
    since = await ctx.db.get_meta("feedback:since")
    events = adapter.pull_events(since)
    new = 0
    latest = since or ""
    for ev in events:
        if await apply_event(ctx, ev):
            new += 1
        if ev.ts and ev.ts > latest:
            latest = ev.ts
    if latest:
        await ctx.db.set_meta("feedback:since", latest)
    await ctx.db.set_meta("feedback:last_run", now_iso())
    if new:
        log.info("feedback: %d new event(s) applied", new)
    return new
