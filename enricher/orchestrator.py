"""Runs the pipeline: N asyncio workers per stage claim jobs; periodic tasks re-arm discovery and
re-crawls, write the CSVs and pull sender feedback; pause/resume via the meta table (UI/CLI);
graceful shutdown releases running jobs so nothing is lost."""
from __future__ import annotations

import asyncio
import logging
import os
import signal
import traceback
from datetime import timedelta

from .budget import BudgetExceeded
from .config import STAGES
from .context import Context
from .db import dumps, loads, now_iso, utcnow
from .export.csv_writer import write_all
from .llm.client import LLMError, LLMTransient
from .net.fetcher import FetchBlocked
from .queue import Job
from .sources import SOURCE_IDS
from .stages import handlers
from .stages.s9_feedback import run_feedback

log = logging.getLogger("enricher.run")
LLM_STAGES = {"classify", "people", "openings", "discover"}


class Orchestrator:
    def __init__(self, ctx: Context, *, max_jobs: int | None = None, stages: list[str] | None = None,
                 periodic: bool = True, source_id: int | None = None):
        self.ctx = ctx
        self.with_periodic = periodic
        self.source_id = source_id          # a source agent only claims discover jobs for its own source
        self.errors = 0
        self.last_error = ""
        self.handlers = handlers()
        self.stop = asyncio.Event()
        self.max_jobs = max_jobs
        self.done_jobs = 0
        self.stages = list(STAGES) if stages is None else list(stages)   # [] = no workers (housekeeping)
        self.worker_prefix = f"w{os.getpid()}-"
        self._paused: dict[str, bool] = {}
        self._paused_all = False
        self._llm_pause_until = None

    # -- control --------------------------------------------------------------------------------
    async def refresh_control(self) -> None:
        self._paused_all = (await self.ctx.db.get_meta("control:paused_all", "0")) == "1"
        self._paused = loads(await self.ctx.db.get_meta("control:paused_stages", "{}"), {})

    def is_paused(self, stage: str) -> bool:
        if self._paused_all or self._paused.get(stage):
            return True
        if stage in LLM_STAGES and self._llm_pause_until and utcnow() < self._llm_pause_until:
            return True
        return False

    @staticmethod
    async def set_paused(db, stage: str | None, paused: bool) -> None:
        if stage is None:
            await db.set_meta("control:paused_all", "1" if paused else "0")
        else:
            cur = loads(await db.get_meta("control:paused_stages", "{}"), {})
            cur[stage] = paused
            await db.set_meta("control:paused_stages", dumps(cur))

    # -- workers -------------------------------------------------------------------------------
    async def worker(self, stage: str, idx: int) -> None:
        wid = f"{self.worker_prefix}{stage}-{idx}"
        handler = self.handlers[stage]
        idle = 0.5
        while not self.stop.is_set():
            if self.is_paused(stage) or (self.max_jobs and self.done_jobs >= self.max_jobs):
                await asyncio.sleep(1.0)
                continue
            job = await self.ctx.queue.claim(stage, wid, self.source_id if stage == "discover" else None)
            if job is None:
                await asyncio.sleep(min(idle, 10.0))
                idle = min(idle * 1.5, 10.0)
                continue
            idle = 0.5
            await self.run_job(stage, handler, job)

    async def run_job(self, stage: str, handler, job: Job) -> None:
        try:
            await handler(self.ctx, job)
        except asyncio.CancelledError:
            await self.ctx.queue.release(job)
            raise
        except BudgetExceeded as exc:
            log.warning("%s job %s: %s -> stage paused until budget allows", stage, job.id, exc)
            self._llm_pause_until = utcnow() + timedelta(hours=1)
            await self.ctx.db.set_meta("control:budget_note", f"{now_iso()} {exc}")
            await self.ctx.queue.release(job, run_after=utcnow() + timedelta(hours=1))
            return
        except LLMTransient as exc:
            self._err(exc)
            await self.ctx.queue.fail(job, f"transient: {exc}")
            return
        except LLMError as exc:
            self._err(exc)
            await self.ctx.queue.fail(job, f"llm: {exc}", dead=True)
            return
        except FetchBlocked as exc:
            self._err(exc)
            await self.ctx.queue.fail(job, f"blocked: {exc}", retry_in=timedelta(hours=6))
            return
        except Exception as exc:
            self._err(exc)
            log.warning("%s job %s failed: %s", stage, job.id, exc, exc_info=log.isEnabledFor(logging.DEBUG))
            await self.ctx.queue.fail(job, f"{type(exc).__name__}: {exc}\n{traceback.format_exc()[-600:]}")
            return
        # a handler may have released/deferred the job itself; only mark done if still running
        row = await self.ctx.db.fetchone("SELECT status FROM jobs WHERE id=?", (job.id,))
        if row and row["status"] == "running":
            await self.ctx.queue.complete(job)
        self.done_jobs += 1

    def _err(self, exc: Exception) -> None:
        self.errors += 1
        self.last_error = f"{type(exc).__name__}: {exc}"[:300]

    # -- periodic tasks ------------------------------------------------------------------------
    async def schedule_discovery(self) -> None:
        """Arm discover jobs whose interval has passed, and re-crawl openings older than N days."""
        s = self.ctx.settings
        intervals = {
            "contacts_sheet": 7 * 24,
            "seed_csv": s.recrawl.seed_days * 24, "funding_news": s.recrawl.funding_news_days * 24, "yc": s.recrawl.yc_days * 24,
            "hn_hiring": s.recrawl.hn_days * 24, "internshala": s.jobboards.run_every_hours, "naukri": s.jobboards.run_every_hours,
        }
        for name, sid in SOURCE_IDS.items():
            if name in ("internshala", "naukri") and name not in s.jobboards.enabled:
                continue
            last = await self.ctx.db.get_meta(f"source:{name}:last_run")
            due = True
            if last:
                from .net.fetcher import days_ago

                age_h = (days_ago(last) or 0) * 24
                due = age_h >= intervals[name]
            if name == "contacts_sheet" and not due:
                from .sources.contacts_sheet import sheet_path

                p = sheet_path(s)
                seen = await self.ctx.db.get_meta("source:contacts_sheet:mtime")
                due = p.exists() and (seen is None or float(seen) != p.stat().st_mtime)
            if due:
                await self.ctx.queue.enqueue("discover", "source", sid, force=True, priority=5 if name == "contacts_sheet" else -1)
        cutoff = (utcnow() - timedelta(days=s.recrawl.openings_days)).isoformat(timespec="seconds")
        rows = await self.ctx.db.fetchall(
            "SELECT id FROM companies WHERE status IN ('resolved','classified') AND domain IS NOT NULL AND openings_checked_at<? LIMIT 200", (cutoff,))
        for r in rows:
            await self.ctx.queue.enqueue("openings", "company", r["id"], force=True, priority=-2)

    async def periodic(self) -> None:
        s = self.ctx.settings
        last_csv = last_fb = last_sched = 0.0
        loop = asyncio.get_running_loop()
        while not self.stop.is_set():
            now = loop.time()
            try:
                await self.refresh_control()
                if now - last_sched >= 300:
                    await self.schedule_discovery()
                    last_sched = now
                if now - last_csv >= s.export.csv_every_min * 60:
                    await write_all(s, self.ctx.db)
                    last_csv = now
                if now - last_fb >= s.export.feedback_every_min * 60:
                    await run_feedback(self.ctx)
                    await refresh_evidence(self.ctx)
                    last_fb = now
                await self.ctx.db.set_meta("run:heartbeat", now_iso())
                await self.ctx.db.set_meta("run:stats", dumps(self.ctx.stats))
            except Exception as exc:
                log.warning("periodic task error: %s", exc)
            await asyncio.sleep(2.0)

    # -- lifecycle -----------------------------------------------------------------------------
    async def run(self) -> None:
        ctx = self.ctx
        if self.with_periodic:
            await ctx.queue.recover_stale()
        await self.refresh_control()
        if self.with_periodic:
            await self.schedule_discovery()
        tasks: list[asyncio.Task] = []
        for stage in self.stages:
            n = ctx.settings.concurrency.for_stage(stage)
            for i in range(n):
                tasks.append(asyncio.create_task(self.worker(stage, i), name=f"{stage}-{i}"))
        if self.with_periodic:
            tasks.append(asyncio.create_task(self.periodic(), name="periodic"))
        await ctx.db.set_meta("run:started_at", now_iso())
        await ctx.db.set_meta("run:pid", str(os.getpid()))
        log.info("enricher running: %d tasks across %d stages (pid %d)", len(tasks), len(self.stages), os.getpid())
        try:
            if self.max_jobs:
                while not self.stop.is_set() and self.done_jobs < self.max_jobs:
                    await asyncio.sleep(0.5)
                    if not await self.ctx.db.fetchone("SELECT 1 FROM jobs WHERE status IN ('queued','running','failed') AND run_after<=?", (now_iso(),)):
                        await asyncio.sleep(2.0)
                        if not await self.ctx.db.fetchone("SELECT 1 FROM jobs WHERE status IN ('queued','running','failed') AND run_after<=?", (now_iso(),)):
                            break
            else:
                await self.stop.wait()
        finally:
            self.stop.set()
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            released = await ctx.queue.release_all_running(self.worker_prefix)
            if self.with_periodic:
                try:
                    await write_all(ctx.settings, ctx.db)
                except Exception as exc:
                    log.warning("final csv write failed: %s", exc)
            await ctx.db.set_meta("run:stopped_at", now_iso())
            log.info("stopped; released %d running job(s); stats %s", released, ctx.stats)

    def install_signal_handlers(self) -> None:
        loop = asyncio.get_running_loop()

        def _stop(*_):
            log.info("shutdown requested")
            self.stop.set()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, _stop)
            except (NotImplementedError, RuntimeError):
                signal.signal(sig, lambda *_: _stop())


async def refresh_evidence(ctx: Context) -> int:
    """Pull delivered/bounced addresses from the tracker; re-run the pattern stage for every company whose
    domain gained evidence (canary delivered, a bounce...). When port 25 just opened, re-check parked and
    pattern-proven contacts so they can be upgraded to SMTP-verified (or caught as invalid)."""
    from .verify.proof import refresh_delivered

    changed = await refresh_delivered(ctx)
    n = 0
    for dom in changed:
        for r in await ctx.db.fetchall("SELECT id FROM companies WHERE domain=? AND status!='rejected'", (dom,)):
            await ctx.queue.enqueue("patterns", "company", r["id"], force=True, priority=6)
            n += 1
    opened = await ctx.db.get_meta("smtp:port25_changed_at")
    handled = await ctx.db.get_meta("smtp:port25_handled_at")
    if opened and opened != handled and (await ctx.db.get_meta("smtp:port25")) == "open":
        rows = await ctx.db.fetchall("SELECT id FROM contacts WHERE state IN ('parked','ready') AND COALESCE(evidence_level,'') IN ('L3','L5','L6')")
        for r in rows:
            await ctx.queue.enqueue("verify", "contact", r["id"], force=True, priority=4)
        await ctx.db.set_meta("smtp:port25_handled_at", opened)
        log.info("port 25 opened: %d contacts queued for SMTP verification", len(rows))
    if changed:
        log.info("evidence refresh: %d domain(s) changed, %d company pattern job(s) queued", len(changed), n)
    return n
