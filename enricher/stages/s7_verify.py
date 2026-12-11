"""Stage 7: prove the address (PLAN §8). valid -> ready; published+MX -> ready; else parked/invalid.
If a guessed candidate is invalid and the person has more candidates waiting, those run next; once one
candidate is `ready`, the person's other candidates are dropped (state invalid, 'sibling verified')."""
from __future__ import annotations

import logging
from datetime import timedelta

from ..context import Context
from ..db import now_iso, utcnow
from ..queue import Job
from ..verify.engine import RateLimited

log = logging.getLogger("enricher.verify_stage")


async def run(ctx: Context, job: Job) -> None:
    row = await ctx.db.fetchone("SELECT * FROM contacts WHERE id=?", (job.entity_id,))
    if not row:
        return
    ct = dict(row)
    if ct["state"] in ("suppressed", "exported", "invalid"):
        return
    # a sibling candidate for the same person is already proven: this one is not needed
    if ct["person_id"] and ct["origin"] == "pattern_guess":
        sib = await ctx.db.fetchone("SELECT id FROM contacts WHERE person_id=? AND id!=? AND state IN ('ready','exported')", (ct["person_id"], ct["id"]))
        if sib:
            await _set(ctx, ct["id"], "invalid", "skipped", "sibling candidate already verified")
            return
        # verify guesses in confidence order: wait while a more likely sibling is still a candidate
        better = await ctx.db.fetchone(
            "SELECT id FROM contacts WHERE person_id=? AND id!=? AND state='candidate' AND email_confidence>? ", (ct["person_id"], ct["id"], ct["email_confidence"] or 0))
        if better:
            await ctx.queue.release(job, run_after=utcnow() + timedelta(minutes=10))
            return
    try:
        v = await ctx.verifier.verify_address(ct["email"], origin=ct["origin"])
    except RateLimited as exc:
        log.info("verify %s deferred: %s", ct["email"], exc)
        await ctx.queue.release(job, run_after=utcnow() + timedelta(minutes=ctx.settings.smtp.greylist_retry_min))
        return
    if v.result == "unknown" and v.detail.startswith("greylisted") and (job.attempts == 0):
        # one retry after the greylist wait, then it stays unknown (parked)
        await ctx.queue.fail(job, "greylisted; retrying once", retry_in=timedelta(minutes=ctx.settings.smtp.greylist_retry_min))
        return
    if v.state == "parked" and ct["contact_type"] == "person" and ct["origin"] != "published" and ctx.hunter.configured \
            and (ct.get("email_confidence") or 0) >= 0.6:
        hres, hdetail = await ctx.hunter.verify(ct["email"])
        if hres == "valid":
            await _set(ctx, ct["id"], "ready", "valid", f"{v.detail} | {hdetail}", origin="hunter")
            await ctx.queue.enqueue("export", "contact", ct["id"], priority=job.priority)
            return
        if hres == "invalid":
            v.result, v.state, v.detail = "invalid", "invalid", f"{v.detail} | {hdetail}"
    await _set(ctx, ct["id"], v.state, v.result, v.detail)
    ctx.bump(f"verify.{v.result}")
    if v.state == "ready":
        await ctx.queue.enqueue("export", "contact", ct["id"], priority=job.priority)
        if ct["person_id"]:
            await ctx.db.execute(
                "UPDATE contacts SET state='invalid', verify_result='skipped', verify_detail='sibling candidate verified', updated_at=? "
                "WHERE person_id=? AND id!=? AND state='candidate'", (now_iso(), ct["person_id"], ct["id"]))


async def _set(ctx: Context, cid: int, state: str, result: str, detail: str, origin: str | None = None) -> None:
    ts = now_iso()
    if origin:
        await ctx.db.execute("UPDATE contacts SET state=?, verify_result=?, verify_detail=?, verified_at=?, origin=?, updated_at=? WHERE id=?",
                             (state, result, detail[:300], ts, origin, ts, cid))
    else:
        await ctx.db.execute("UPDATE contacts SET state=?, verify_result=?, verify_detail=?, verified_at=?, updated_at=? WHERE id=?",
                             (state, result, detail[:300], ts, ts, cid))
