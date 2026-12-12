"""`python -m enricher ...`  (or enricher.bat ...)"""
from __future__ import annotations

import asyncio
import json
import logging
import logging.handlers
import sys
from pathlib import Path
from typing import Optional

import typer

from . import __version__
from .config import ROOT, STAGES, load_settings

app = typer.Typer(add_completion=False, no_args_is_help=True, help="Contact Enricher: Indian companies -> right person -> proven email.")
profile_app = typer.Typer(help="Resume -> skills profile; show the active search profile.")
app.add_typer(profile_app, name="profile")


def _setup_logging(verbose: bool = False) -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass
    level = logging.DEBUG if verbose else logging.INFO
    fmt = logging.Formatter("%(asctime)s %(levelname).1s %(name)s: %(message)s", "%H:%M:%S")
    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    root.addHandler(sh)
    import os

    if not os.getenv("ENRICHER_AGENT"):
        logs = ROOT / "logs"
        logs.mkdir(exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(logs / "enricher.log", maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname).1s %(name)s: %(message)s"))
        root.addHandler(fh)
    for noisy in ("httpx", "httpx2", "httpcore", "openai", "langsmith", "urllib3", "asyncio", "playwright"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    logging.getLogger("trafilatura").setLevel(logging.ERROR)
    import warnings

    warnings.filterwarnings("ignore", category=DeprecationWarning)
    warnings.filterwarnings("ignore", message=".*SOCKS.*")


def _run(coro):
    try:
        return asyncio.run(coro)
    except KeyboardInterrupt:
        typer.echo("interrupted")


async def _ctx():
    from .context import build_context

    return await build_context(load_settings())


@app.callback()
def _main(verbose: bool = typer.Option(False, "--verbose", "-v", help="debug logging")):
    _setup_logging(verbose)


@app.command()
def version():
    typer.echo(f"enricher {__version__}")


# ------------------------------------------------------------------------------------------------
@app.command()
def preflight(calibration: Optional[Path] = typer.Option(None, help="CSV with columns email,expected (valid|invalid)")):
    """Phase 0: port-25 test against 3 providers + calibration; writes smtp.mode to settings.local.yaml."""

    async def go():
        ctx = await _ctx()
        try:
            from .verify.preflight import persist, run_preflight

            rep = await run_preflight(ctx.settings, ctx.db, calibration)
            typer.echo("\nPort 25 reachability:")
            for prov, (ok, msg) in rep.port25.items():
                typer.echo(f"  {prov:10} {'OPEN  ' if ok else 'CLOSED'} {msg}")
            if rep.calibration:
                typer.echo("\nCalibration:")
                for c in rep.calibration:
                    flag = "ok " if (c["expected"] == "valid" and c["result"] in ("valid", "catch_all")) or (c["expected"] == "invalid" and c["result"] != "valid") else "BAD"
                    typer.echo(f"  {flag} {c['email']:40} expected={c['expected']:7} got={c['result']:10} {c['provider']:9} {c['detail'][:70]}")
                typer.echo(f"\nSummary: {json.dumps(rep.summary())}")
            for n in rep.notes:
                typer.echo(f"NOTE: {n}")
            docs = persist(ctx.settings, rep)
            typer.echo(f"\nPort 25 here: {'usable' if rep.mode == 'smtp' else 'blocked'}. smtp.mode stays 'auto' ({ctx.settings.local_settings_path}): "
                       f"SMTP checks start by themselves whenever port 25 works. Numbers appended to {docs}")
        finally:
            await ctx.aclose()

    _run(go())


@app.command()
def run(single: bool = typer.Option(False, "--single", help="old mode: every stage in this one process"),
        max_jobs: Optional[int] = typer.Option(None, help="--single only: stop after N jobs (testing)"),
        stages: Optional[str] = typer.Option(None, help="--single only: comma-separated subset of stages"),
        only: Optional[str] = typer.Option(None, help="agents mode: comma-separated subset of agents (see `enricher agents`)"),
        ui: bool = typer.Option(False, help="also serve the web UI (http://127.0.0.1:8775)")):
    """Start the pipeline. Default: one process per agent (sources + stages + housekeeping), supervised and
    restarted on crash. Ctrl+C (or `enricher stop`) stops everything cleanly."""

    async def go_single():
        ctx = await _ctx()
        from .orchestrator import Orchestrator

        orch = Orchestrator(ctx, max_jobs=max_jobs, stages=[x.strip() for x in stages.split(",")] if stages else None)
        orch.install_signal_handlers()
        server_task = None
        if ui:
            from .ui.app import serve

            server_task = asyncio.create_task(serve(ctx, orch))
        try:
            await orch.run()
        finally:
            if server_task:
                server_task.cancel()
                await asyncio.gather(server_task, return_exceptions=True)
            await ctx.aclose()
        typer.echo(f"done. jobs run: {orch.done_jobs}; stats: {ctx.stats}")

    async def go_agents():
        from .agents import Supervisor

        sup = Supervisor(load_settings(), only=[x.strip() for x in only.split(",")] if only else None)
        server_task = ui_ctx = None
        if ui:
            from .ui.app import serve

            ui_ctx = await _ctx()
            server_task = asyncio.create_task(serve(ui_ctx, None))
        try:
            await sup.run()
        finally:
            if server_task:
                from .ui.app import stop_servers

                stop_servers()
                try:
                    await asyncio.wait_for(server_task, timeout=5)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    server_task.cancel()
            if ui_ctx:
                await ui_ctx.aclose()

    _run(go_single() if single else go_agents())


@app.command(hidden=True)
def agent(name: str):
    """(internal) run one agent; started by `enricher run`."""
    from .agents import run_agent

    code = _run(run_agent(name))
    raise typer.Exit(code or 0)


@app.command()
def stop():
    """Ask a running `enricher run` (and all its agents) to stop cleanly."""

    async def go():
        from .db import Database

        s = load_settings()
        db = await Database(s.db_path).open()
        try:
            await db.set_meta("control:shutdown", "1")
        finally:
            await db.close()
        typer.echo("stop requested; agents exit after their current job (a few seconds)")

    _run(go())


@app.command()
def agents():
    """List agents: alive, last heartbeat, jobs done, errors, restarts."""

    async def go():
        from .agents import agent_names
        from .db import Database
        from .net.fetcher import days_ago

        s = load_settings()
        db = await Database(s.db_path).open()
        try:
            rows = {r["name"]: dict(r) for r in await db.fetchall("SELECT * FROM agents")}
            typer.echo(f"supervisor heartbeat: {await db.get_meta('supervisor:heartbeat') or 'not running'}   port 25: "
                       f"{await db.get_meta('smtp:port25') or 'unknown'} (checked {await db.get_meta('smtp:port25_checked_at')})")
            typer.echo(f"{'agent':26}{'status':11}{'pid':>7}{'beat(s)':>9}{'done':>7}{'errors':>7}{'restarts':>9}  last error")
            for n in agent_names(s):
                r = rows.get(n, {})
                age = days_ago(r.get("heartbeat")) if r.get("heartbeat") else None
                beat = f"{age * 86400:.0f}" if age is not None else "-"
                typer.echo(f"{n:26}{(r.get('status') or '-'):11}{str(r.get('pid') or '-'):>7}{beat:>9}{r.get('done', 0):>7}{r.get('errors', 0):>7}"
                           f"{r.get('restarts', 0):>9}  {(r.get('last_error') or '')[:70]}")
        finally:
            await db.close()

    _run(go())


@app.command()
def pause(stage: str = typer.Argument("all", help="stage name or 'all'")):
    """Stop claiming new jobs (takes effect within ~2 s in a running `enricher run`)."""
    _control(stage, True)


@app.command()
def resume(stage: str = typer.Argument("all")):
    _control(stage, False)


def _control(stage: str, paused: bool) -> None:
    if stage != "all" and stage not in STAGES:
        raise typer.BadParameter(f"stage must be one of {STAGES} or 'all'")

    async def go():
        from .db import Database
        from .orchestrator import Orchestrator

        s = load_settings()
        db = await Database(s.db_path).open()
        try:
            await Orchestrator.set_paused(db, None if stage == "all" else stage, paused)
        finally:
            await db.close()
        typer.echo(f"{'paused' if paused else 'resumed'}: {stage}")

    _run(go())


@app.command()
def status():
    """Per-stage job counts, companies/contacts by state, throughput last hour, recent errors."""

    async def go():
        from .db import Database, loads
        from .queue import Queue

        s = load_settings()
        db = await Database(s.db_path).open()
        try:
            q = Queue(db, s.queue)
            counts, hourly = await q.counts(), await q.done_last_hour()
            typer.echo(f"DB: {s.db_path}")
            hb = await db.get_meta("run:heartbeat")
            typer.echo(f"runner heartbeat: {hb or 'not running'}   paused_all={await db.get_meta('control:paused_all','0')} paused_stages={await db.get_meta('control:paused_stages','{}')}")
            typer.echo(f"{'stage':15}{'queued':>8}{'running':>8}{'failed':>8}{'done':>8}{'dead':>6}{'done/1h':>9}")
            for st in STAGES:
                c = counts.get(st, {})
                typer.echo(f"{st:15}{c.get('queued',0):>8}{c.get('running',0):>8}{c.get('failed',0):>8}{c.get('done',0):>8}{c.get('dead',0):>6}{hourly.get(st,0):>9}")
            comp = {r['status']: r['n'] for r in await db.fetchall("SELECT status, COUNT(*) n FROM companies GROUP BY status")}
            cont = {r['state']: r['n'] for r in await db.fetchall("SELECT state, COUNT(*) n FROM contacts GROUP BY state")}
            typer.echo(f"companies: {comp}")
            typer.echo(f"people: {await db.scalar('SELECT COUNT(*) FROM people')}   openings: {await db.scalar('SELECT COUNT(*) FROM openings')}   known_emails: {await db.scalar('SELECT COUNT(*) FROM known_emails')}")
            typer.echo(f"contacts: {cont}")
            for name in ("seed_csv", "internshala", "naukri", "funding_news", "yc", "hn_hiring"):
                last = await db.get_meta(f"source:{name}:last_run")
                paused = await db.get_meta(f"jobboard:{name}:paused_until")
                if last or paused:
                    typer.echo(f"  source {name:13} last_run={last} items={await db.get_meta(f'source:{name}:last_count')}" + (f" PAUSED until {paused}" if paused else ""))
            errs = await q.recent_errors(8)
            if errs:
                typer.echo("recent errors:")
                for e in errs:
                    typer.echo(f"  #{e['id']} {e['stage']} {e['entity_type']}:{e['entity_id']} [{e['status']} x{e['attempts']}] {(e['last_error'] or '').splitlines()[0][:110]}")
            typer.echo(f"CSV: {s.connections_csv}  (last write {await db.get_meta('export:last_csv_write')})")
        finally:
            await db.close()

    _run(go())


@app.command()
def budget():
    """Spend vs caps this month: OpenAI ($), Brave (free-credit queries), DuckDuckGo queries today."""

    async def go():
        from .budget import Budget
        from .db import Database

        s = load_settings()
        db = await Database(s.db_path).open()
        try:
            b = Budget(db, s)
            for st in await b.all_status():
                typer.echo(f"{st.service:7} month {st.month_used:.4g}/{st.month_cap:g} {st.unit:8} today {st.day_used:.4g}/{st.day_cap:.3g}  {'BLOCKED' if st.blocked else ''}")
            ddg = await db.scalar("SELECT COUNT(*) FROM ledger WHERE service='ddg' AND ts>=?", (Budget._day_start(),), 0)
            typer.echo(f"ddg     today {ddg}/{s.search.max_queries_per_day} queries (self-imposed cap)")
            for row in await b.spend_by_stage("openai"):
                typer.echo(f"  openai {row['stage'] or '-':14} calls={row['calls']:5} tokens={int(row['units'] or 0):9} ${row['cost'] or 0:.4f}")
            note = await db.get_meta("control:budget_note")
            if note:
                typer.echo(f"last cap event: {note}")
        finally:
            await db.close()

    _run(go())


@app.command()
def export():
    """Rewrite connections.csv / connections_ready.csv from the DB right now."""

    async def go():
        from .db import Database
        from .export.csv_writer import write_all

        s = load_settings()
        db = await Database(s.db_path).open()
        try:
            res = await write_all(s, db)
            typer.echo(f"{res}  -> {s.connections_csv} , {s.ready_csv}")
        finally:
            await db.close()

    _run(go())


@app.command()
def discover(source: str = typer.Argument(..., help="contacts_sheet | seed_csv | internshala | naukri | funding_news | yc | hn_hiring")):
    """Run one source now and queue what it finds."""
    from .sources import SOURCE_IDS

    if source not in SOURCE_IDS:
        raise typer.BadParameter(f"source must be one of {sorted(SOURCE_IDS)}")

    async def go():
        ctx = await _ctx()
        try:
            from .queue import Job
            from .stages import s1_discover

            await s1_discover.run(ctx, Job(0, "discover", "source", SOURCE_IDS[source], 0, 0))
            typer.echo(f"discover {source}: {await ctx.db.get_meta(f'source:{source}:last_count')} items; stats {ctx.stats}")
            rep = await ctx.db.get_meta(f"source:{source}:report")
            if rep:
                typer.echo(f"report: {rep}")
        finally:
            await ctx.aclose()

    _run(go())


@app.command()
def verify(email: str):
    """Verify one address by hand (uses the real probe and the hourly caps)."""

    async def go():
        ctx = await _ctx()
        try:
            from .verify.proof import assess, domain_evidence
            from .net.denylist import registrable_domain

            row = await ctx.db.fetchone("SELECT * FROM contacts WHERE email=?", (email.lower(),))
            ct = dict(row) if row else {"email": email.lower(), "origin": "pattern_guess", "contact_type": "person", "origin_url": None}
            person = None
            if row and row["person_id"]:
                p = await ctx.db.fetchone("SELECT * FROM people WHERE id=?", (row["person_id"],))
                person = dict(p) if p else None
            ev = await domain_evidence(ctx, registrable_domain(email.split("@")[-1]))
            a = await assess(ctx, ct, person)
            typer.echo(f"{email}: level={a.level} state={a.state} smtp={a.verify_result}\n  {a.detail}\n  domain format: {ev.pattern} ({ev.reason})")
        finally:
            await ctx.aclose()

    _run(go())


@app.command()
def feedback():
    """Pull bounces/replies from the tracker DB once and apply them."""

    async def go():
        ctx = await _ctx()
        try:
            from .stages.s9_feedback import run_feedback

            n = await run_feedback(ctx)
            typer.echo(f"feedback: {n} new event(s)")
        finally:
            await ctx.aclose()

    _run(go())


@app.command()
def revalidate():
    """Re-apply the current person rules to people already found (after a rules change); bad ones are removed
    and their contacts invalidated, then the CSVs are rewritten (sheet rows become `withdrawn`)."""

    async def go():
        ctx = await _ctx()
        try:
            from .export.csv_writer import write_all
            from .stages.s5_people import revalidate as rv

            res = await rv(ctx)
            out = await write_all(ctx.settings, ctx.db)
            typer.echo(f"{res}; sheet: {out['sheet_rows']} rows, withdrawn {out['withdrawn']}")
        finally:
            await ctx.aclose()

    _run(go())


@app.command("retry-dead")
def retry_dead(stage: Optional[str] = typer.Argument(None)):
    async def go():
        from .db import Database
        from .queue import Queue

        s = load_settings()
        db = await Database(s.db_path).open()
        try:
            n = await Queue(db, s.queue).retry_dead(stage)
            typer.echo(f"re-queued {n} dead job(s)")
        finally:
            await db.close()

    _run(go())


@app.command()
def ui(port: Optional[int] = typer.Option(None), host: Optional[str] = typer.Option(None)):
    """Serve the web UI on its own (http://127.0.0.1:8775). Controls work on a separately running `enricher run`."""

    async def go():
        ctx = await _ctx()
        try:
            from .ui.app import serve

            await serve(ctx, None, host=host, port=port)
        finally:
            await ctx.aclose()

    _run(go())


@profile_app.command("build")
def profile_build(resume: Path = typer.Option(ROOT / "resume.pdf", help="resume PDF")):
    """Resume PDF -> data/enricher/skills_profile.json (one LLM call)."""

    async def go():
        ctx = await _ctx()
        try:
            from .stages.s0_profile import build_skills_profile

            data = await build_skills_profile(ctx, resume)
            typer.echo(json.dumps({k: v for k, v in data.items() if k != "projects"}, indent=2, ensure_ascii=False))
            typer.echo(f"projects: {[p['name'] for p in data.get('projects', [])]}")
        finally:
            await ctx.aclose()

    _run(go())


@profile_app.command("show")
def profile_show():
    s = load_settings()
    from .config import load_profile

    p = load_profile(s)
    typer.echo(f"{s.profile_path}\n{json.dumps(p.model_dump(), indent=2, ensure_ascii=False)}")
    if s.skills_profile_path.exists():
        typer.echo(f"skills profile: {s.skills_profile_path}")
    else:
        typer.echo("skills profile: not built yet (enricher profile build)")


if __name__ == "__main__":
    app()
