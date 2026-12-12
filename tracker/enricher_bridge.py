"""The contact finder (enricher/) inside the tracker's UI and API.

The tracker server never imports the enricher's async code. It reads data/enricher/enricher.db directly
(SQLite WAL, short statements), writes only the control rows the enricher itself reads (pause flags,
shutdown, queued jobs, manual suppress / re-check), edits the profile and settings files, and starts the
pipeline as a detached `python -m enricher run` so it keeps running when the UI window closes.
One-shot commands (preflight, revalidate, ...) run as tracker jobs with their output in the Activity log."""
from __future__ import annotations

import copy
import json
import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from .config import ROOT

DATA = Path(os.getenv("ENRICHER_DATA_DIR", str(ROOT / "data" / "enricher")))
if not DATA.is_absolute():
    DATA = ROOT / DATA
DB = DATA / "enricher.db"
PROFILE = DATA / "profile.yaml"
LOCAL_SETTINGS = DATA / "settings.local.yaml"
DEFAULT_SETTINGS = ROOT / "enricher" / "config" / "settings.yaml"
DEFAULT_PROFILE = ROOT / "enricher" / "config" / "profile.yaml"
SUPERVISOR_LOG = ROOT / "logs" / "enricher_supervisor.log"

STAGES = ["discover", "resolve_domain", "openings", "classify", "people", "people_search", "patterns", "verify", "export"]
SOURCES = {"contacts_sheet": 7, "seed_csv": 1, "internshala": 2, "naukri": 3, "funding_news": 4, "yc": 5, "hn_hiring": 6}
READY_LEVELS = ("L1", "L2", "L3", "L4")
ACTIONS = {  # name -> (enricher CLI args, label)
    "export": (["export"], "Write the CSVs now"),
    "revalidate": (["revalidate"], "Re-check people against the current rules"),
    "retry_dead": (["retry-dead"], "Retry failed jobs"),
    "preflight": (["preflight"], "Port-25 test"),
    "profile_build": (["profile", "build"], "Build skills profile from resume.pdf"),
    "feedback": (["feedback"], "Pull bounces/replies into the finder"),
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _age_s(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt).total_seconds()
    except ValueError:
        return None


def connect(write: bool = False) -> sqlite3.Connection | None:
    if not DB.exists():
        return None
    con = sqlite3.connect(str(DB), timeout=30) if write else sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=30000")
    return con


def _meta(con, key: str, default=None):
    r = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r["value"] if r and r["value"] is not None else default


def _set_meta(con, key: str, value: str) -> None:
    con.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


# ------------------------------------------------------------------------------------------- settings
def _read_yaml(p: Path) -> dict:
    if not p.exists():
        return {}
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}


def _merge(a: dict, b: dict) -> dict:
    out = copy.deepcopy(a)
    for k, v in (b or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else copy.deepcopy(v)
    return out


def effective_settings() -> dict:
    return _merge(_read_yaml(DEFAULT_SETTINGS), _read_yaml(LOCAL_SETTINGS))


# what the UI may change (dotted key -> (type, min, max)); everything else stays in the yaml files
EDITABLE = {
    "budgets.openai_monthly_usd": (float, 0, 500),
    "budgets.brave_monthly_queries": (int, 0, 1000),
    "search.max_queries_per_day": (int, 0, 2000),
    "search.brave_daily_max": (int, 0, 50),
    "search.queries_per_company": (int, 0, 6),
    "search.provider": (str, None, None),
    "people.max_pages_per_company": (int, 1, 30),
    "proof.min_examples": (int, 1, 10),
    "proof.canary": (bool, None, None),
    "smtp.mode": (str, None, None),
    "jobboards.enabled": (list, None, None),
    "agents.sources": (list, None, None),
    "export.csv_every_min": (int, 1, 120),
    "ui.autostart_pipeline": (bool, None, None),
    **{f"concurrency.{s}": (int, 0, 16) for s in STAGES},
}
CHOICES = {"search.provider": ("ddg", "brave", "none"), "smtp.mode": ("auto", "smtp", "no_smtp")}


def _get(d: dict, dotted: str):
    for p in dotted.split("."):
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d


def settings_view() -> dict:
    eff = effective_settings()
    return {k: _get(eff, k) for k in EDITABLE}


def save_settings(changes: dict) -> dict:
    local = _read_yaml(LOCAL_SETTINGS)
    for key, value in changes.items():
        if key not in EDITABLE:
            raise ValueError(f"{key} cannot be changed from the UI")
        typ, lo, hi = EDITABLE[key]
        if typ is bool:
            value = bool(value)
        elif typ is list:
            value = [str(x) for x in (value or [])]
        elif typ is str:
            value = str(value)
            if key in CHOICES and value not in CHOICES[key]:
                raise ValueError(f"{key} must be one of {CHOICES[key]}")
        else:
            value = typ(value)
            if (lo is not None and value < lo) or (hi is not None and value > hi):
                raise ValueError(f"{key} must be between {lo} and {hi}")
        node = local
        parts = key.split(".")
        for p in parts[:-1]:
            node = node.setdefault(p, {})
        node[parts[-1]] = value
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = LOCAL_SETTINGS.with_suffix(".tmp")
    tmp.write_text(yaml.safe_dump(local, sort_keys=False), encoding="utf-8")
    os.replace(tmp, LOCAL_SETTINGS)
    return settings_view()


# ------------------------------------------------------------------------------------------- profile
PROFILE_KEYS = ("roles", "keywords_include", "keywords_exclude", "employment", "work_mode", "locations_ok", "company_types",
                "contact_targets", "max_contacts_per_company", "include_no_opening_companies", "board_roles", "company_name_exclude")
BUCKETS = ("founder", "cto", "eng_head", "eng_manager", "tech_lead", "recruiter")


def profile_view() -> dict:
    p = _read_yaml(PROFILE) or _read_yaml(DEFAULT_PROFILE)
    skills = DATA / "skills_profile.json"
    out = {k: p.get(k) for k in PROFILE_KEYS}
    out["skills_profile"] = json.loads(skills.read_text(encoding="utf-8")) if skills.exists() else None
    out["buckets"] = list(BUCKETS)
    return out


def save_profile(p: dict) -> dict:
    cur = _read_yaml(PROFILE) or _read_yaml(DEFAULT_PROFILE)
    for k in PROFILE_KEYS:
        if k not in p:
            continue
        v = p[k]
        if k == "contact_targets":
            v = {t: [b for b in (v.get(t) or []) if b in BUCKETS] for t in ("startup", "scaleup", "established")}
        elif k == "max_contacts_per_company":
            v = max(1, min(50, int(v)))
        elif k == "include_no_opening_companies":
            v = bool(v)
        else:
            v = [str(x).strip() for x in (v or []) if str(x).strip()]
        cur[k] = v
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = PROFILE.with_suffix(".tmp")
    tmp.write_text(yaml.safe_dump(cur, sort_keys=False, allow_unicode=True), encoding="utf-8")
    os.replace(tmp, PROFILE)
    return profile_view()


# ------------------------------------------------------------------------------------------- overview
def overview() -> dict:
    con = connect()
    if con is None:
        return {"installed": True, "db": False, "running": False, "settings": settings_view()}
    try:
        hb = _meta(con, "supervisor:heartbeat")
        hb_age = _age_s(hb)
        running = hb_age is not None and hb_age < 30
        agents = []
        stale = float(_get(effective_settings(), "agents.stale_after_s") or 120)
        for r in con.execute("SELECT * FROM agents ORDER BY name"):
            age = _age_s(r["heartbeat"])
            agents.append({**dict(r), "beat_s": None if age is None else int(age),
                           "alive": running and r["status"] == "running" and age is not None and age < stale})
        counts: dict[str, dict[str, int]] = {}
        for r in con.execute("SELECT stage, status, COUNT(*) n FROM jobs GROUP BY stage, status"):
            counts.setdefault(r["stage"], {})[r["status"]] = r["n"]
        hour = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="seconds")
        done_1h = {r["stage"]: r["n"] for r in con.execute("SELECT stage, COUNT(*) n FROM jobs WHERE status='done' AND finished_at>=? GROUP BY stage", (hour,))}
        paused_stages = json.loads(_meta(con, "control:paused_stages", "{}") or "{}")
        day = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")
        month = datetime.now(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")

        def spent(service: str, since: str, col: str) -> float:
            return float(con.execute(f"SELECT COALESCE(SUM({col}),0) FROM ledger WHERE service=? AND ts>=?", (service, since)).fetchone()[0])

        eff = effective_settings()
        sources = []
        for name in SOURCES:
            sources.append({"name": name, "last_run": _meta(con, f"source:{name}:last_run"), "items": _meta(con, f"source:{name}:last_count"),
                            "paused_until": _meta(con, f"jobboard:{name}:paused_until"),
                            "enabled": name in (eff.get("agents", {}).get("sources") or []) and
                                       (name not in ("internshala", "naukri") or name in (eff.get("jobboards", {}).get("enabled") or []))})
        errors = [dict(r) for r in con.execute(
            "SELECT id, stage, entity_type, entity_id, status, attempts, substr(last_error,1,300) AS last_error, updated_at FROM jobs "
            "WHERE last_error IS NOT NULL AND status IN ('failed','dead') ORDER BY updated_at DESC LIMIT 12")]
        sheet = _sheet_counts(eff)
        return {
            "db": True, "running": running, "supervisor_heartbeat": hb, "supervisor_pid": _meta(con, "supervisor:pid"),
            "stopping": _meta(con, "control:shutdown", "0") == "1" and running,
            "paused_all": _meta(con, "control:paused_all", "0") == "1", "paused_stages": paused_stages,
            "port25": _meta(con, "smtp:port25", "unknown"), "port25_checked": _meta(con, "smtp:port25_checked_at"),
            "search_paused_until": _meta(con, "search:ddg:paused_until"), "budget_note": _meta(con, "control:budget_note"),
            "last_csv": _meta(con, "export:last_csv_write"),
            "agents": agents, "stages": [{"stage": s, **counts.get(s, {}), "done_1h": done_1h.get(s, 0), "paused": bool(paused_stages.get(s))} for s in STAGES],
            "companies": {r["status"]: r["n"] for r in con.execute("SELECT status, COUNT(*) n FROM companies GROUP BY status")},
            "contacts": {r["state"]: r["n"] for r in con.execute("SELECT state, COUNT(*) n FROM contacts GROUP BY state")},
            "levels": {(r["evidence_level"] or "-"): r["n"] for r in con.execute("SELECT evidence_level, COUNT(*) n FROM contacts GROUP BY evidence_level")},
            "people": {(r["origin"] or "-"): r["n"] for r in con.execute("SELECT origin, COUNT(*) n FROM people GROUP BY origin")},
            "budget": {
                "openai_month": round(spent("openai", month, "cost_usd"), 4), "openai_cap": float(_get(eff, "budgets.openai_monthly_usd") or 0),
                "openai_today": round(spent("openai", day, "cost_usd"), 4),
                "ddg_today": int(spent("ddg", day, "units")), "ddg_cap": int(_get(eff, "search.max_queries_per_day") or 0),
                "brave_month": int(spent("brave", month, "units")), "brave_cap": int(_get(eff, "budgets.brave_monthly_queries") or 0),
                "brave_key": bool(os.getenv("BRAVE_API_KEY", "").strip()),
            },
            "sources": sources, "errors": errors, "sheet": sheet,
            "llm": _llm_status(con, eff, day),
            "actions": {k: v[1] for k, v in ACTIONS.items()},
        }
    finally:
        con.close()


def _llm_status(con, eff: dict, day: str) -> list[dict]:
    """The failover chain: each provider, whether it is usable, down until when (and why), calls today."""
    out = []
    for p in (_get(eff, "llm.providers") or [{"name": "openai"}]):
        name = p.get("name")
        needs_key = bool(p.get("needs_key"))
        has_key = not needs_key or bool(os.getenv(p.get("api_key_env") or "", "").strip())
        until = _meta(con, f"llm:down:{name}")
        down = bool(until and until > now_iso())
        service = "openai" if name == "openai" else f"llm:{name}"
        calls = con.execute("SELECT COUNT(*) FROM ledger WHERE service=? AND ts>=?", (service, day)).fetchone()[0]
        out.append({"name": name, "model": p.get("model") or _get(eff, "llm.default_model"), "enabled": p.get("enabled", True) and has_key,
                    "free": name != "openai", "down_until": until if down else None,
                    "down_reason": _meta(con, f"llm:down_reason:{name}") if down else None, "calls_today": calls})
    return out


def _sheet_counts(eff: dict) -> dict:
    import csv

    p = Path(_get(eff, "export.enriched_sheet") or "sheets/Enriched_Contacts.csv")
    p = p if p.is_absolute() else ROOT / p
    out = {"path": str(p.relative_to(ROOT)) if p.is_relative_to(ROOT) else str(p), "rows": 0, "status": {}}
    if p.exists():
        try:
            with p.open("r", encoding="utf-8-sig", newline="") as fh:
                for r in csv.DictReader(fh):
                    out["rows"] += 1
                    s = (r.get("Status") or "").strip() or "null"
                    out["status"][s] = out["status"].get(s, 0) + 1
        except OSError:
            pass
    return out


# ------------------------------------------------------------------------------------------- contacts
VIEWS = {
    "verified": "c.state IN ('ready','exported') AND c.evidence_level IN ('L1','L2','L3','L4')",
    "waiting": "c.canary = 0 AND c.state IN ('ready','exported')",
    "parked": "c.state = 'parked'",
    "invalid": "c.state = 'invalid'",
    "suppressed": "c.state = 'suppressed'",
    "all": "1=1",
}


def contacts(view: str = "verified", q: str = "", page: int = 1, per: int = 50) -> dict:
    con = connect()
    if con is None:
        return {"rows": [], "total": 0, "counts": {}}
    try:
        where = VIEWS.get(view, VIEWS["verified"])
        args: list = []
        if q:
            where += " AND (c.email LIKE ? OR co.name LIKE ? OR p.full_name LIKE ? OR p.title LIKE ?)"
            args += [f"%{q}%"] * 4
        base = "FROM contacts c JOIN companies co ON co.id=c.company_id LEFT JOIN people p ON p.id=c.person_id"
        total = con.execute(f"SELECT COUNT(*) {base} WHERE {where}", args).fetchone()[0]
        rows = con.execute(
            f"SELECT c.id, c.email, c.state, c.evidence_level, c.evidence_detail, c.canary, c.origin, c.origin_url, c.priority, c.contact_type, "
            f"c.verified_at, c.export_blocked, p.full_name, p.title, p.role_bucket, p.source_url AS person_source, p.origin AS person_origin, "
            f"co.name AS company, co.domain, co.company_type {base} WHERE {where} "
            f"ORDER BY CASE WHEN c.evidence_level IN ('L1','L2','L3','L4') THEN 0 ELSE 1 END, c.priority DESC NULLS LAST, c.updated_at DESC "
            f"LIMIT ? OFFSET ?", (*args, per, (max(1, page) - 1) * per)).fetchall()
        counts = {v: con.execute(f"SELECT COUNT(*) {base} WHERE {w}").fetchone()[0] for v, w in VIEWS.items() if v != "all"}
        return {"rows": [dict(r) for r in rows], "total": total, "counts": counts, "page": page, "per": per}
    finally:
        con.close()


def contact_action(cid: int, action: str) -> dict:
    con = connect(write=True)
    if con is None:
        raise ValueError("no finder database yet: start the pipeline once")
    try:
        r = con.execute("SELECT email FROM contacts WHERE id=?", (cid,)).fetchone()
        if not r:
            raise KeyError(cid)
        ts = now_iso()
        if action == "suppress":
            con.execute("INSERT OR REPLACE INTO suppression(email_or_domain,reason,ts) VALUES(?,?,?)", (r["email"], "manual (UI)", ts))
            con.execute("UPDATE contacts SET state='suppressed', export_blocked='manual', canary=NULL, updated_at=? WHERE id=?", (ts, cid))
        elif action == "recheck":
            con.execute("UPDATE contacts SET state='candidate', updated_at=? WHERE id=? AND state IN ('parked','ready')", (ts, cid))
            _enqueue(con, "verify", "contact", cid, priority=10)
        else:
            raise ValueError(f"unknown action {action}")
        con.commit()
        return {"ok": True}
    finally:
        con.close()


# ------------------------------------------------------------------------------------------- control
def _enqueue(con, stage: str, entity_type: str, entity_id: int, priority: int = 5) -> None:
    ts = now_iso()
    con.execute(
        "INSERT INTO jobs(stage,entity_type,entity_id,status,priority,attempts,run_after,created_at,updated_at) VALUES(?,?,?,'queued',?,0,?,?,?) "
        "ON CONFLICT(stage,entity_type,entity_id) DO UPDATE SET status='queued', attempts=0, run_after=excluded.run_after, "
        "priority=excluded.priority, last_error=NULL, locked_by=NULL, locked_at=NULL, updated_at=excluded.updated_at "
        "WHERE jobs.status IN ('done','dead','failed')",
        (stage, entity_type, entity_id, priority, ts, ts, ts))


def set_paused(stage: str, paused: bool) -> dict:
    con = connect(write=True)
    if con is None:
        raise ValueError("no finder database yet: start the pipeline once")
    try:
        if stage == "all":
            _set_meta(con, "control:paused_all", "1" if paused else "0")
        elif stage in STAGES:
            cur = json.loads(_meta(con, "control:paused_stages", "{}") or "{}")
            cur[stage] = paused
            _set_meta(con, "control:paused_stages", json.dumps(cur))
        else:
            raise ValueError(f"unknown stage {stage}")
        con.commit()
        return {"ok": True}
    finally:
        con.close()


def discover_now(source: str) -> dict:
    if source not in SOURCES:
        raise ValueError(f"unknown source {source}")
    con = connect(write=True)
    if con is None:
        raise ValueError("no finder database yet: start the pipeline once")
    try:
        _enqueue(con, "discover", "source", SOURCES[source], priority=6)
        con.commit()
        return {"ok": True}
    finally:
        con.close()


def _python() -> str:
    """The interpreter of the shared venv (this process runs in it when started by start.bat)."""
    venv = ROOT / ".venv" / "Scripts" / "python.exe"
    return str(venv) if venv.exists() else sys.executable


def start_pipeline() -> dict:
    ov = overview()
    if ov.get("running"):
        return {"ok": True, "already": True}
    if DB.exists():
        con = connect(write=True)
        try:
            _set_meta(con, "control:shutdown", "0")
            con.commit()
        finally:
            con.close()
    SUPERVISOR_LOG.parent.mkdir(parents=True, exist_ok=True)
    log = open(SUPERVISOR_LOG, "a", encoding="utf-8")
    flags = 0
    if os.name == "nt":
        # its own process group and no console: the pipeline keeps running if the UI window is closed
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    proc = subprocess.Popen([_python(), "-W", "ignore", "-m", "enricher", "run"], cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, env=env, creationflags=flags, close_fds=True)
    log.close()
    return {"ok": True, "pid": proc.pid}


def stop_pipeline() -> dict:
    con = connect(write=True)
    if con is None:
        return {"ok": True}
    try:
        _set_meta(con, "control:shutdown", "1")
        con.commit()
    finally:
        con.close()
    return {"ok": True}


def run_action(name: str, log, should_stop) -> dict:
    """Run one enricher CLI command, streaming its output into the tracker job log."""
    if name not in ACTIONS:
        raise ValueError(f"unknown action {name}")
    args, label = ACTIONS[name]
    log(f"$ enricher {' '.join(args)}   ({label})")
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    proc = subprocess.Popen([_python(), "-W", "ignore", "-m", "enricher", *args], cwd=str(ROOT), stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env, text=True, encoding="utf-8",
                            errors="replace", creationflags=flags)
    assert proc.stdout is not None
    for line in proc.stdout:
        log(line.rstrip())
        if should_stop():
            proc.terminate()
            log("stopped")
            break
    code = proc.wait()
    log(f"exit code {code}")
    if code:
        raise RuntimeError(f"enricher {' '.join(args)} failed (exit {code})")
    return {"ok": True}


def autostart_if_enabled() -> None:
    if _get(effective_settings(), "ui.autostart_pipeline"):
        try:
            start_pipeline()
        except Exception as exc:  # noqa: BLE001
            print(f"finder autostart failed: {exc}", flush=True)
