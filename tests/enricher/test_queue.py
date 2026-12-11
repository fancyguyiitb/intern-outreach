from datetime import timedelta

from enricher.db import now_iso, utcnow


async def test_double_enqueue_is_one_job(queue):
    assert await queue.enqueue("classify", "company", 7) is True
    assert await queue.enqueue("classify", "company", 7) is False
    assert (await queue.counts())["classify"]["queued"] == 1


async def test_claim_complete(queue):
    await queue.enqueue("classify", "company", 1)
    job = await queue.claim("classify", "w1")
    assert job and job.entity_id == 1
    assert await queue.claim("classify", "w2") is None  # already running
    await queue.complete(job)
    assert (await queue.counts())["classify"] == {"done": 1}


async def test_fail_backoff_then_dead(queue, settings):
    await queue.enqueue("verify", "contact", 3)
    for attempt in range(settings.queue.max_attempts):
        job = await queue.claim("verify", "w")
        if job is None:  # waiting out the backoff: pull run_after back for the test
            await queue.db.execute("UPDATE jobs SET run_after=? WHERE entity_id=3", (now_iso(),))
            job = await queue.claim("verify", "w")
        status = await queue.fail(job, "boom")
    assert status == "dead"
    row = await queue.db.fetchone("SELECT status, attempts, last_error FROM jobs WHERE entity_id=3")
    assert row["status"] == "dead" and row["attempts"] == settings.queue.max_attempts and "boom" in row["last_error"]
    assert await queue.retry_dead() == 1
    assert (await queue.counts())["verify"] == {"queued": 1}


async def test_backoff_delays_retry(queue):
    await queue.enqueue("openings", "company", 9)
    job = await queue.claim("openings", "w")
    await queue.fail(job, "later")
    assert await queue.claim("openings", "w") is None  # run_after is 1 minute ahead
    row = await queue.db.fetchone("SELECT status, run_after FROM jobs WHERE entity_id=9")
    assert row["status"] == "failed" and row["run_after"] > now_iso()


async def test_stale_lock_recovery(queue, settings):
    await queue.enqueue("people", "company", 5)
    job = await queue.claim("people", "dead-worker")
    old = (utcnow() - timedelta(minutes=settings.queue.stale_minutes + 1)).isoformat(timespec="seconds")
    await queue.db.execute("UPDATE jobs SET locked_at=? WHERE id=?", (old, job.id))
    assert await queue.recover_stale() == 1
    again = await queue.claim("people", "w2")
    assert again and again.id == job.id


async def test_force_rearms_done_job_only(queue):
    await queue.enqueue("openings", "company", 2)
    job = await queue.claim("openings", "w")
    assert await queue.enqueue("openings", "company", 2, force=True) is False  # running: untouched
    await queue.complete(job)
    assert await queue.enqueue("openings", "company", 2, force=True) is True
    assert (await queue.counts())["openings"] == {"queued": 1}


async def test_release_does_not_count_attempt(queue):
    await queue.enqueue("verify", "contact", 11)
    job = await queue.claim("verify", "w")
    await queue.release(job)
    row = await queue.db.fetchone("SELECT status, attempts FROM jobs WHERE id=?", (job.id,))
    assert row["status"] == "queued" and row["attempts"] == 0
