"""Web UI: FastAPI + Jinja2 + HTMX + SortableJS. Pages: Live, Profile, Run, Review, Budget.
Runs inside `enricher run --ui` or on its own (`enricher ui`); control goes through the meta table."""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import yaml
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from ..config import STAGES, Profile, load_profile, save_profile
from ..db import loads, now_iso
from ..export.csv_writer import write_all
from ..orchestrator import Orchestrator
from ..queue import Queue

log = logging.getLogger("enricher.ui")
TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def create_app(ctx, orch: Orchestrator | None) -> FastAPI:
    app = FastAPI(title="Contact Enricher", docs_url=None, redoc_url=None)
    db = ctx.db
    queue = Queue(db, ctx.settings.queue)

    def render(request: Request, name: str, **kw):
        kw.setdefault("stages", STAGES)
        kw.setdefault("settings", ctx.settings)
        return TEMPLATES.TemplateResponse(request, name, kw)

    async def live_data() -> dict:
        counts, hourly = await queue.counts(), await queue.done_last_hour()
        comp = {r["status"]: r["n"] for r in await db.fetchall("SELECT status, COUNT(*) n FROM companies GROUP BY status")}
        cont = {r["state"]: r["n"] for r in await db.fetchall("SELECT state, COUNT(*) n FROM contacts GROUP BY state")}
        paused_stages = loads(await db.get_meta("control:paused_stages", "{}"), {})
        boards = {}
        for name in ("internshala", "naukri"):
            boards[name] = await db.get_meta(f"jobboard:{name}:paused_until")
        from ..agents import agent_names
        from ..net.fetcher import days_ago

        arows = {r["name"]: dict(r) for r in await db.fetchall("SELECT * FROM agents")}
        agents = []
        for n in agent_names(ctx.settings):
            r = arows.get(n, {"name": n})
            age = days_ago(r.get("heartbeat")) if r.get("heartbeat") else None
            r["beat_s"] = int(age * 86400) if age is not None else None
            r["alive"] = r.get("status") == "running" and r["beat_s"] is not None and r["beat_s"] < ctx.settings.agents.stale_after_s
            agents.append(r)
        levels = {r["evidence_level"] or "-": r["n"] for r in await db.fetchall("SELECT evidence_level, COUNT(*) n FROM contacts GROUP BY evidence_level")}
        return {
            "agents": agents, "levels": levels, "port25": await db.get_meta("smtp:port25") or "unknown",
            "port25_checked": await db.get_meta("smtp:port25_checked_at"), "supervisor": await db.get_meta("supervisor:heartbeat"),
            "ddg_paused": await db.get_meta("search:ddg:paused_until"),
            "counts": counts, "hourly": hourly, "companies": comp, "contacts": cont, "errors": await queue.recent_errors(12),
            "heartbeat": await db.get_meta("run:heartbeat"), "paused_all": (await db.get_meta("control:paused_all", "0")) == "1",
            "paused_stages": paused_stages, "stats": loads(await db.get_meta("run:stats", "{}"), {}), "boards": boards,
            "budget_note": await db.get_meta("control:budget_note"), "last_csv": await db.get_meta("export:last_csv_write"),
            "people": await db.scalar("SELECT COUNT(*) FROM people"), "openings": await db.scalar("SELECT COUNT(*) FROM openings"),
        }

    @app.get("/", response_class=HTMLResponse)
    async def live(request: Request):
        return render(request, "live.html", **await live_data())

    @app.get("/partials/live", response_class=HTMLResponse)
    async def live_partial(request: Request):
        return render(request, "_live.html", **await live_data())

    # -- profile -------------------------------------------------------------------------------
    @app.get("/profile", response_class=HTMLResponse)
    async def profile(request: Request, loaded: str = ""):
        p = load_profile(ctx.settings)
        presets = sorted(x.stem for x in ctx.settings.presets_dir.glob("*.yaml")) if ctx.settings.presets_dir.exists() else []
        return render(request, "profile.html", p=p, presets=presets, loaded=loaded, buckets=["founder", "cto", "eng_head", "eng_manager", "tech_lead", "recruiter"])

    @app.post("/profile")
    async def profile_save(request: Request):
        form = await request.form()
        p = _profile_from_form(form)
        save_profile(ctx.settings, p)
        ctx.reload_profile()
        return RedirectResponse("/profile?loaded=saved", status_code=303)

    @app.post("/profile/preset/save")
    async def preset_save(request: Request, preset_name: str = Form(...)):
        form = await request.form()
        p = _profile_from_form(form)
        ctx.settings.presets_dir.mkdir(parents=True, exist_ok=True)
        safe = "".join(ch for ch in preset_name if ch.isalnum() or ch in " -_").strip() or "preset"
        (ctx.settings.presets_dir / f"{safe}.yaml").write_text(yaml.safe_dump(p.model_dump(), sort_keys=False, allow_unicode=True), encoding="utf-8")
        return RedirectResponse(f"/profile?loaded=preset+saved+{safe}", status_code=303)

    @app.post("/profile/preset/load")
    async def preset_load(name: str = Form(...)):
        path = ctx.settings.presets_dir / f"{name}.yaml"
        if path.exists():
            p = Profile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
            save_profile(ctx.settings, p)
            ctx.reload_profile()
        return RedirectResponse(f"/profile?loaded=loaded+{name}", status_code=303)

    # -- run control ---------------------------------------------------------------------------
    @app.get("/run", response_class=HTMLResponse)
    async def run_page(request: Request):
        d = await live_data()
        return render(request, "run.html", **d, concurrency=ctx.settings.concurrency.model_dump())

    @app.post("/control/{action}/{stage}")
    async def control(action: str, stage: str):
        await Orchestrator.set_paused(db, None if stage == "all" else stage, action == "pause")
        return RedirectResponse("/run", status_code=303)

    @app.post("/control/retry-dead")
    async def retry_dead():
        await queue.retry_dead()
        return RedirectResponse("/run", status_code=303)

    @app.post("/control/discover/{source}")
    async def discover_now(source: str):
        from ..sources import SOURCE_IDS

        if source in SOURCE_IDS:
            await queue.enqueue("discover", "source", SOURCE_IDS[source], force=True, priority=5)
        return RedirectResponse("/run", status_code=303)

    # -- review --------------------------------------------------------------------------------
    @app.get("/review", response_class=HTMLResponse)
    async def review(request: Request, state: str = "ready", q: str = "", page: int = 1):
        states = {"ready": ("ready", "exported"), "parked": ("parked",), "invalid": ("invalid",), "suppressed": ("suppressed",), "candidate": ("candidate",)}  # noqa: E501
        sel = states.get(state, ("ready", "exported"))
        where = f"c.state IN ({','.join('?' * len(sel))})"
        params: list = list(sel)
        if q:
            where += " AND (c.email LIKE ? OR co.name LIKE ? OR p.full_name LIKE ?)"
            params += [f"%{q}%"] * 3
        per = 50
        rows = await db.fetchall(
            f"SELECT c.*, p.full_name, p.title AS person_title, p.role_bucket, p.source_url AS person_source_url, co.name AS company, co.domain AS cdomain, "
            f"co.company_type, co.company_score FROM contacts c JOIN companies co ON co.id=c.company_id LEFT JOIN people p ON p.id=c.person_id "
            f"WHERE {where} ORDER BY c.priority DESC NULLS LAST, c.updated_at DESC LIMIT ? OFFSET ?", (*params, per, (page - 1) * per))
        total = await db.scalar(f"SELECT COUNT(*) FROM contacts c JOIN companies co ON co.id=c.company_id LEFT JOIN people p ON p.id=c.person_id WHERE {where}", params, 0)
        return render(request, "review.html", rows=[dict(r) for r in rows], state=state, q=q, page=page, total=total, per=per)

    @app.post("/review/suppress/{cid}")
    async def suppress(cid: int, state: str = Form("ready")):
        row = await db.fetchone("SELECT email FROM contacts WHERE id=?", (cid,))
        if row:
            ts = now_iso()
            await db.execute("INSERT OR REPLACE INTO suppression(email_or_domain,reason,ts) VALUES(?,?,?)", (row["email"], "manual (UI)", ts))
            await db.execute("UPDATE contacts SET state='suppressed', export_blocked='manual', updated_at=? WHERE id=?", (ts, cid))
        return RedirectResponse(f"/review?state={state}", status_code=303)

    @app.post("/review/reverify/{cid}")
    async def reverify(cid: int, state: str = Form("parked")):
        await db.execute("UPDATE contacts SET state='candidate', updated_at=? WHERE id=? AND state IN ('parked','ready')", (now_iso(), cid))
        await queue.enqueue("verify", "contact", cid, force=True, priority=10)
        return RedirectResponse(f"/review?state={state}", status_code=303)

    @app.post("/review/export-now")
    async def export_now():
        await write_all(ctx.settings, db)
        return RedirectResponse("/review", status_code=303)

    # -- budget --------------------------------------------------------------------------------
    @app.get("/budget", response_class=HTMLResponse)
    async def budget(request: Request):
        st = await ctx.budget.all_status()
        by_stage = await ctx.budget.spend_by_stage("openai")
        import os

        ls_project = os.getenv("LANGSMITH_PROJECT", "contact-enricher")
        return render(request, "budget.html", statuses=st, by_stage=by_stage, ls_project=ls_project, has_ls=bool(os.getenv("LANGSMITH_API_KEY")))

    @app.get("/health", response_class=PlainTextResponse)
    async def health():
        return "ok"

    return app


def _profile_from_form(form) -> Profile:
    def lst(key: str) -> list[str]:
        raw = form.get(key, "") or ""
        return [x.strip() for x in raw.replace("\n", ",").split(",") if x.strip()]

    types = lst("company_types")
    targets = {}
    for t in ("startup", "scaleup", "established"):
        targets[t] = lst(f"targets_{t}")
    return Profile(
        roles=lst("roles"), keywords_include=lst("keywords_include"), keywords_exclude=lst("keywords_exclude"),
        employment=lst("employment") or ["internship"], work_mode=lst("work_mode") or ["remote"], locations_ok=lst("locations_ok") or ["India", "Remote"],
        company_types=types or ["startup", "scaleup", "established"], contact_targets=targets,
        max_contacts_per_company=int(form.get("max_contacts_per_company") or 2),
        include_no_opening_companies=form.get("include_no_opening_companies") == "on", board_roles=lst("board_roles"),
        company_name_exclude=lst("company_name_exclude"),
    )


SERVERS: list = []


def stop_servers() -> None:
    for srv in SERVERS:
        srv.should_exit = True


async def serve(ctx, orch: Orchestrator | None, *, host: str | None = None, port: int | None = None) -> None:
    import uvicorn

    app = create_app(ctx, orch)
    cfg = uvicorn.Config(app, host=host or ctx.settings.ui.host, port=port or ctx.settings.ui.port, log_level="warning", loop="asyncio")
    server = uvicorn.Server(cfg)
    SERVERS.append(server)
    log.info("UI at http://%s:%s", cfg.host, cfg.port)
    try:
        await server.serve()
    except asyncio.CancelledError:
        # stopping with the pipeline: ask uvicorn to exit instead of tearing it down mid-request
        server.should_exit = True
        await asyncio.sleep(0.3)
