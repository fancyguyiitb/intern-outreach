"""Job queue on the `jobs` table: enqueue (idempotent), claim (atomic), complete, fail (backoff), dead,
stale-lock recovery. Workers call these; stages never touch the jobs table directly."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .config import QueueCfg
from .db import Database, now_iso, utcnow

log = logging.getLogger("enricher.queue")


@dataclass
class Job:
    id: int
    stage: str
    entity_type: str
    entity_id: int
    attempts: int
    priority: int

    @classmethod
    def from_row(cls, row) -> "Job":
        return cls(
            id=row["id"], stage=row["stage"], entity_type=row["entity_type"], entity_id=row["entity_id"],
            attempts=row["attempts"], priority=row["priority"],
        )


class Queue:
    def __init__(self, db: Database, cfg: QueueCfg):
        self.db = db
        self.cfg = cfg

    async def enqueue(
        self, stage: str, entity_type: str, entity_id: int, *, priority: int = 0,
        run_after: datetime | None = None, force: bool = False,
    ) -> bool:
        """Add a job. A job that already exists (any status) is left alone unless force=True, in which
        case a done/dead/failed job is reset to queued (used for periodic re-crawls). Returns True
        when a job was created or re-armed."""
        ra = (run_after or utcnow()).isoformat(timespec="seconds")
        ts = now_iso()
        if force:
            sql = (
                "INSERT INTO jobs(stage,entity_type,entity_id,status,priority,attempts,run_after,created_at,updated_at) "
                "VALUES(?,?,?,'queued',?,0,?,?,?) "
                "ON CONFLICT(stage,entity_type,entity_id) DO UPDATE SET "
                "status='queued', attempts=0, run_after=excluded.run_after, priority=excluded.priority, "
                "last_error=NULL, locked_by=NULL, locked_at=NULL, updated_at=excluded.updated_at "
                "WHERE jobs.status IN ('done','dead','failed') "
                "RETURNING id"
            )
        else:
            sql = (
                "INSERT INTO jobs(stage,entity_type,entity_id,status,priority,attempts,run_after,created_at,updated_at) "
                "VALUES(?,?,?,'queued',?,0,?,?,?) "
                "ON CONFLICT(stage,entity_type,entity_id) DO NOTHING RETURNING id"
            )
        row = await self.db.execute_returning(sql, (stage, entity_type, entity_id, priority, ra, ts, ts))
        return row is not None

    async def claim(self, stage: str, worker_id: str, entity_id: int | None = None) -> Job | None:
        """Atomically take the best runnable job of `stage` (optionally only for one entity, e.g. one source)."""
        ts = now_iso()
        extra, params = "", [worker_id, ts, ts, stage, ts]
        if entity_id is not None:
            extra = " AND entity_id=?"
            params.append(entity_id)
        row = await self.db.execute_returning(
            "UPDATE jobs SET status='running', locked_by=?, locked_at=?, updated_at=? "
            "WHERE id = (SELECT id FROM jobs WHERE stage=? AND status IN ('queued','failed') AND run_after<=?" + extra +
            " ORDER BY priority DESC, id LIMIT 1) AND status IN ('queued','failed') RETURNING *",
            tuple(params),
        )
        return Job.from_row(row) if row else None

    async def complete(self, job: Job) -> None:
        ts = now_iso()
        await self.db.execute(
            "UPDATE jobs SET status='done', finished_at=?, locked_by=NULL, locked_at=NULL, last_error=NULL, updated_at=? WHERE id=?",
            (ts, ts, job.id),
        )

    async def fail(self, job: Job, error: str, *, retry_in: timedelta | None = None, dead: bool = False) -> str:
        """Record a failure. Returns the new status: 'failed' (will retry after backoff) or 'dead'."""
        attempts = job.attempts + 1
        ts = now_iso()
        err = (error or "")[:2000]
        if dead or attempts >= self.cfg.max_attempts:
            await self.db.execute(
                "UPDATE jobs SET status='dead', attempts=?, last_error=?, finished_at=?, locked_by=NULL, locked_at=NULL, updated_at=? WHERE id=?",
                (attempts, err, ts, ts, job.id),
            )
            log.error("job %s %s/%s dead after %d attempts: %s", job.id, job.stage, job.entity_id, attempts, err[:200])
            return "dead"
        if retry_in is None:
            idx = min(attempts - 1, len(self.cfg.backoff_minutes) - 1)
            retry_in = timedelta(minutes=self.cfg.backoff_minutes[idx])
        ra = (utcnow() + retry_in).isoformat(timespec="seconds")
        await self.db.execute(
            "UPDATE jobs SET status='failed', attempts=?, last_error=?, run_after=?, locked_by=NULL, locked_at=NULL, updated_at=? WHERE id=?",
            (attempts, err, ra, ts, job.id),
        )
        return "failed"

    async def release(self, job: Job, *, run_after: datetime | None = None) -> None:
        """Put a running job back without counting an attempt (shutdown, pause, budget cap)."""
        ra = (run_after or utcnow()).isoformat(timespec="seconds")
        await self.db.execute(
            "UPDATE jobs SET status='queued', run_after=?, locked_by=NULL, locked_at=NULL, updated_at=? WHERE id=? AND status='running'",
            (ra, now_iso(), job.id),
        )

    async def recover_stale(self) -> int:
        cutoff = (utcnow() - timedelta(minutes=self.cfg.stale_minutes)).isoformat(timespec="seconds")
        n = await self.db.execute(
            "UPDATE jobs SET status='queued', locked_by=NULL, locked_at=NULL, updated_at=? WHERE status='running' AND locked_at<?",
            (now_iso(), cutoff),
        )
        if n:
            log.warning("recovered %d stale running job(s)", n)
        return n or 0

    async def release_all_running(self, worker_prefix: str) -> int:
        n = await self.db.execute(
            "UPDATE jobs SET status='queued', locked_by=NULL, locked_at=NULL, updated_at=? WHERE status='running' AND locked_by LIKE ?",
            (now_iso(), worker_prefix + "%"),
        )
        return n or 0

    async def counts(self) -> dict[str, dict[str, int]]:
        rows = await self.db.fetchall("SELECT stage, status, COUNT(*) AS n FROM jobs GROUP BY stage, status")
        out: dict[str, dict[str, int]] = {}
        for r in rows:
            out.setdefault(r["stage"], {})[r["status"]] = r["n"]
        return out

    async def recent_errors(self, limit: int = 20) -> list[dict]:
        rows = await self.db.fetchall(
            "SELECT id, stage, entity_type, entity_id, status, attempts, last_error, updated_at FROM jobs "
            "WHERE last_error IS NOT NULL ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        )
        return [dict(r) for r in rows]

    async def done_last_hour(self) -> dict[str, int]:
        cutoff = (utcnow() - timedelta(hours=1)).isoformat(timespec="seconds")
        rows = await self.db.fetchall(
            "SELECT stage, COUNT(*) AS n FROM jobs WHERE status='done' AND finished_at>=? GROUP BY stage", (cutoff,)
        )
        return {r["stage"]: r["n"] for r in rows}

    async def retry_dead(self, stage: str | None = None) -> int:
        if stage:
            n = await self.db.execute(
                "UPDATE jobs SET status='queued', attempts=0, run_after=?, updated_at=? WHERE status='dead' AND stage=?",
                (now_iso(), now_iso(), stage),
            )
        else:
            n = await self.db.execute(
                "UPDATE jobs SET status='queued', attempts=0, run_after=?, updated_at=? WHERE status='dead'",
                (now_iso(), now_iso()),
            )
        return n or 0


__all__ = ["Queue", "Job", "timezone"]
