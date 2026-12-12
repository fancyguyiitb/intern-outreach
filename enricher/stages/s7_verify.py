"""Stage 7: put every candidate on the proof ladder (verify/proof.assess).
L1-L4 -> ready (then export); L5/L6 -> parked; disproven -> invalid. When a person has several guesses
and one becomes ready, the others are dropped. Re-run whenever the domain's evidence changes."""
from __future__ import annotations

import logging
from datetime import timedelta

from ..context import Context
from ..db import now_iso, utcnow
from ..queue import Job
from ..verify.proof import assess
from ..verify.smtp_probe import RateLimited

log = logging.getLogger("enricher.verify_stage")


async def run(ctx: Context, job: Job) -> None:
    row = await ctx.db.fetchone("SELECT * FROM contacts WHERE id=?", (job.entity_id,))
    if not row:
        return
    ct = dict(row)
    if ct["state"] in ("suppressed", "invalid"):
        return
    if ct["person_id"] and ct["origin"] == "pattern_guess":
        sib = await ctx.db.fetchone("SELECT id FROM contacts WHERE person_id=? AND id!=? AND state IN ('ready','exported')", (ct["person_id"], ct["id"]))
        if sib:
            await _set(ctx, ct["id"], "invalid", "skipped", "L6", "another address of this person is already proven")
            return
    person = None
    if ct["person_id"]:
        p = await ctx.db.fetchone("SELECT * FROM people WHERE id=?", (ct["person_id"],))
        person = dict(p) if p else None
    try:
        a = await assess(ctx, ct, person)
    except RateLimited as exc:
        log.info("verify %s deferred: %s", ct["email"], exc)
        await ctx.queue.release(job, run_after=utcnow() + timedelta(minutes=ctx.settings.smtp.greylist_retry_min))
        return
    # an exported contact that is no longer provable is withdrawn (the sheet writer marks its row)
    new_state = a.state
    if ct["state"] == "exported" and a.state == "ready":
        new_state = "exported"
    await _set(ctx, ct["id"], new_state, a.verify_result, a.level, a.detail)
    ctx.bump(f"proof.{a.level}")
    if a.state == "ready":
        await ctx.queue.enqueue("export", "contact", ct["id"], priority=job.priority, force=True)
        if ct["person_id"]:
            await ctx.db.execute(
                "UPDATE contacts SET state='invalid', verify_result='skipped', evidence_level='L6', evidence_detail='another address of this person is proven', "
                "updated_at=? WHERE person_id=? AND id!=? AND state IN ('candidate','parked') AND origin='pattern_guess'", (now_iso(), ct["person_id"], ct["id"]))


async def _set(ctx: Context, cid: int, state: str, result: str, level: str, detail: str) -> None:
    ts = now_iso()
    await ctx.db.execute(
        "UPDATE contacts SET state=?, verify_result=?, verify_detail=?, evidence_level=?, evidence_detail=?, verified_at=?, updated_at=? WHERE id=?",
        (state, result, detail[:300], level, detail[:300], ts, ts, cid))
