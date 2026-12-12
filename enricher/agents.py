"""Parallel agents: one OS process per job, supervised by `enricher run`.

Agents
  source agents     contacts_sheet, internshala, naukri, funding_news, yc, hn_hiring
                    each claims only its own discover jobs (armed by housekeeping on its schedule)
  stage agents      resolve_domain, openings, classify, people, patterns, verify, export
                    each runs concurrency.<stage> async workers on its queue
  housekeeping      arms discovery and re-crawls, writes the CSVs, pulls tracker feedback and delivery
                    evidence, recovers stale jobs, notices when port 25 opens

All agents share data/enricher/enricher.db (SQLite WAL, short write transactions) and the host_slots
table, so per-site politeness holds across processes. A crashed or hung agent (no heartbeat for
agents.stale_after_s) is restarted with backoff; its running jobs are released first.
Stop: Ctrl+C in the supervisor window, or `enricher stop` (sets control:shutdown; agents exit in ~2 s)."""
from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from .config import ROOT, Settings, load_settings
from .db import Database, now_iso
from .net.fetcher import days_ago
from .sources import SOURCE_IDS

log = logging.getLogger("enricher.agents")
HOUSEKEEPING = "housekeeping"


def agent_names(settings: Settings) -> list[str]:
    names = [HOUSEKEEPING]
    for s in settings.agents.sources:
        if s in SOURCE_IDS and not (s in ("internshala", "naukri") and s not in settings.jobboards.enabled):
            names.append(f"source:{s}")
    names += [f"stage:{s}" for s in settings.agents.stages]
    return names


# -------------------------------------------------------------------------------------------------
# inside an agent process
# -------------------------------------------------------------------------------------------------
async def run_agent(name: str) -> int:
    from .context import build_context
    from .orchestrator import Orchestrator

    settings = load_settings()
    ctx = await build_context(settings)
    db = ctx.db
    if name == HOUSEKEEPING:
        orch = Orchestrator(ctx, stages=[], periodic=True)
        kind = "housekeeping"
    elif name.startswith("source:"):
        src = name.split(":", 1)[1]
        orch = Orchestrator(ctx, stages=["discover"], periodic=False, source_id=SOURCE_IDS[src])
        orch.ctx.settings.concurrency.discover = 1
        kind = "source"
    elif name.startswith("stage:"):
        orch = Orchestrator(ctx, stages=[name.split(":", 1)[1]], periodic=False)
        kind = "stage"
    else:
        raise SystemExit(f"unknown agent {name}")
    orch.install_signal_handlers()
    pid = os.getpid()
    await db.execute(
        "INSERT INTO agents(name,pid,kind,status,started_at,heartbeat,done,errors) VALUES(?,?,?,?,?,?,0,0) "
        "ON CONFLICT(name) DO UPDATE SET pid=excluded.pid, kind=excluded.kind, status='running', started_at=excluded.started_at, "
        "heartbeat=excluded.heartbeat, done=0, errors=0, last_error=NULL",
        (name, pid, kind, "running", now_iso(), now_iso()))

    async def heartbeat():
        while not orch.stop.is_set():
            try:
                if (await db.get_meta("control:shutdown", "0")) == "1":
                    log.info("%s: shutdown requested", name)
                    orch.stop.set()
                    break
                await db.execute("UPDATE agents SET heartbeat=?, done=?, errors=?, last_error=? WHERE name=?",
                                 (now_iso(), orch.done_jobs, orch.errors, orch.last_error or None, name))
            except Exception as exc:
                log.debug("heartbeat: %s", exc)
            await asyncio.sleep(min(2.0, settings.agents.heartbeat_s))

    hb = asyncio.create_task(heartbeat())
    code = 0
    try:
        await orch.run()
    except Exception as exc:
        log.exception("%s crashed: %s", name, exc)
        code = 1
        try:
            await db.execute("UPDATE agents SET status='crashed', last_error=? WHERE name=?", (f"{type(exc).__name__}: {exc}"[:300], name))
        except Exception:
            pass
    finally:
        hb.cancel()
        await asyncio.gather(hb, return_exceptions=True)
        if code == 0:
            try:
                await db.execute("UPDATE agents SET status='stopped', heartbeat=?, done=?, errors=? WHERE name=?",
                                 (now_iso(), orch.done_jobs, orch.errors, name))
            except Exception:
                pass
        await ctx.aclose()
    return code


# -------------------------------------------------------------------------------------------------
# supervisor
# -------------------------------------------------------------------------------------------------
@dataclass
class Child:
    name: str
    proc: subprocess.Popen | None = None
    started: float = 0.0
    restarts: int = 0
    next_start: float = 0.0
    log_path: Path | None = None
    history: list[float] = field(default_factory=list)


class Supervisor:
    def __init__(self, settings: Settings, only: list[str] | None = None):
        self.settings = settings
        self.names = only or agent_names(settings)
        self.children = {n: Child(n) for n in self.names}
        self.stopping = False
        self.log_dir = ROOT / "logs" / "agents"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.db: Database | None = None

    async def _guard_single(self) -> None:
        hb = await self.db.get_meta("supervisor:heartbeat")
        pid = await self.db.get_meta("supervisor:pid")
        if hb and pid and str(os.getpid()) != pid and (days_ago(hb) or 1) * 86400 < 30:
            raise SystemExit(f"another `enricher run` (pid {pid}) is already running; stop it first (enricher stop)")

    def _spawn(self, c: Child) -> None:
        safe = c.name.replace(":", "_")
        c.log_path = self.log_dir / f"{safe}.log"
        if c.log_path.exists() and c.log_path.stat().st_size > 10 * 1024 * 1024:
            old = c.log_path.with_suffix(".log.1")
            try:
                old.unlink(missing_ok=True)
                c.log_path.rename(old)
            except OSError:
                pass
        fh = open(c.log_path, "a", encoding="utf-8")
        env = dict(os.environ, PYTHONIOENCODING="utf-8", ENRICHER_AGENT=c.name, PYTHONUNBUFFERED="1")
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        c.proc = subprocess.Popen([sys.executable, "-W", "ignore", "-m", "enricher", "agent", c.name], cwd=str(ROOT),
                                  stdout=fh, stderr=subprocess.STDOUT, env=env, creationflags=flags)
        fh.close()
        c.started = time.monotonic()
        log.info("started %-24s pid %s  (log %s)", c.name, c.proc.pid, c.log_path.name)

    async def _agent_pids(self, c: Child) -> set[int]:
        """On Windows the venv's python.exe is a launcher that starts the real interpreter as a child, so
        the pid we spawned is not the pid that holds jobs. The agent records its real pid in `agents`."""
        pids = {c.proc.pid} if c.proc else set()
        row = await self.db.fetchone("SELECT pid FROM agents WHERE name=?", (c.name,))
        if row and row["pid"]:
            pids.add(int(row["pid"]))
        return pids

    def _kill(self, c: Child) -> None:
        if not c.proc:
            return
        if os.name == "nt":
            # /T kills the launcher AND the real interpreter it started
            subprocess.run(["taskkill", "/PID", str(c.proc.pid), "/T", "/F"], capture_output=True)
        else:
            c.proc.kill()
        try:
            c.proc.wait(timeout=10)
        except Exception:
            pass

    async def _release(self, pids: set[int]) -> None:
        for pid in pids:
            n = await self.db.execute("UPDATE jobs SET status='queued', locked_by=NULL, locked_at=NULL, updated_at=? "
                                      "WHERE status='running' AND locked_by LIKE ?", (now_iso(), f"w{pid}-%"))
            if n:
                log.info("released %d job(s) held by dead pid %s", n, pid)

    async def _check(self, c: Child) -> None:
        now = time.monotonic()
        if c.proc is None:
            if now >= c.next_start:
                self._spawn(c)
            return
        code = c.proc.poll()
        stale = False
        if code is None and now - c.started > self.settings.agents.stale_after_s:
            row = await self.db.fetchone("SELECT heartbeat FROM agents WHERE name=?", (c.name,))
            age = (days_ago(row["heartbeat"]) or 0) * 86400 if row and row["heartbeat"] else 1e9
            stale = age > self.settings.agents.stale_after_s
            if stale:
                log.warning("%s: no heartbeat for %.0fs, restarting", c.name, age)
                pids = await self._agent_pids(c)
                self._kill(c)
                code = c.proc.poll() if c.proc.poll() is not None else -1
                await self._release(pids)
        if code is None:
            return
        await self._release(await self._agent_pids(c))
        c.proc = None
        if self.stopping or (await self.db.get_meta("control:shutdown", "0")) == "1":
            self.stopping = True
            return
        c.restarts += 1
        c.history = [t for t in c.history if now - t < 3600] + [now]
        backoff = self.settings.agents.restart_backoff_s
        delay = backoff[min(len(c.history) - 1, len(backoff) - 1)]
        c.next_start = now + delay
        await self.db.execute("UPDATE agents SET status=?, restarts=restarts+1 WHERE name=?",
                              ("restarting" if code or stale else "exited", c.name))
        log.warning("%s exited (code %s); restart in %ss (restart #%d)", c.name, code, delay, c.restarts)

    async def run(self) -> None:
        self.db = await Database(self.settings.db_path).open()
        try:
            await self._guard_single()
            await self.db.set_meta("supervisor:pid", str(os.getpid()))
            await self.db.set_meta("supervisor:heartbeat", now_iso())
            await self.db.set_meta("control:shutdown", "0")
            # nothing can be running before agents start: anything marked running is left over from a crash
            n = await self.db.execute("UPDATE jobs SET status='queued', locked_by=NULL, locked_at=NULL, updated_at=? WHERE status='running'", (now_iso(),))
            if n:
                log.info("released %d job(s) left running by an earlier crash", n)
            await self.db.execute("DELETE FROM agents WHERE name NOT IN (%s)" % ",".join("?" * len(self.names)), self.names)
            await self.db.execute("UPDATE agents SET restarts=0, errors=0, done=0, last_error=NULL, status='starting'")
            log.info("supervisor pid %s starting %d agents: %s", os.getpid(), len(self.names), ", ".join(self.names))
            while not self.stopping:
                if (await self.db.get_meta("control:shutdown", "0")) == "1":
                    self.stopping = True
                    break
                for c in self.children.values():
                    await self._check(c)
                    if self.stopping:
                        break
                await self.db.set_meta("supervisor:heartbeat", now_iso())
                await asyncio.sleep(1.0)
        finally:
            await self.shutdown()

    async def shutdown(self) -> None:
        self.stopping = True
        if self.db is None:
            return
        await self.db.set_meta("control:shutdown", "1")
        log.info("stopping agents (they finish their current job, up to 40 s)...")
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline and any(c.proc and c.proc.poll() is None for c in self.children.values()):
            await asyncio.sleep(0.5)
        for c in self.children.values():
            pids = await self._agent_pids(c)
            if c.proc and c.proc.poll() is None:
                log.warning("%s did not stop in time; killing", c.name)
                self._kill(c)
            await self._release(pids)
        try:
            from .export.csv_writer import write_all

            res = await write_all(self.settings, self.db)
            log.info("final CSV write: %s", res)
        except Exception as exc:
            log.warning("final csv write failed: %s", exc)
        await self.db.set_meta("supervisor:heartbeat", "")
        await self.db.close()
        self.db = None
        log.info("all agents stopped")
