"""Local web UI + JSON API. Binds to 127.0.0.1 only; nothing is hosted anywhere."""
from __future__ import annotations

import json
import mimetypes
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import email_sender as es
from applier import llm

from . import ai, config, db, delivery, events, gmail, mailer, scheduler, sheets, writer
from . import enricher_bridge as finder
from . import quality

PAGE = 100


# ----------------------------- background jobs ----------------------------- #
MAX_LINES = 20000  # older log lines are dropped (the UI fetches only new lines anyway)


class Job:
    def __init__(self, kind: str):
        self.id = int(time.time() * 1000)
        self.kind = kind
        self.lines: list[str] = []
        self.dropped = 0  # lines removed from the front; line numbers stay absolute
        self.running = True
        self.stop = False
        self.result: dict | None = None
        self.error: str | None = None
        self.started = db.now()
        self.progress: dict = {}

    def log(self, line: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.lines.append(f"{stamp}  {line}")
        if len(self.lines) > MAX_LINES:
            cut = len(self.lines) - MAX_LINES
            del self.lines[:cut]
            self.dropped += cut
        print(f"[{self.kind}] {line}", flush=True)
        events.bump_job()

    def as_dict(self, since: int = 0) -> dict:
        return {
            "id": self.id, "kind": self.kind, "running": self.running, "started": self.started,
            "lines": self.lines[max(0, since - self.dropped):], "since": max(since, self.dropped),
            "total_lines": self.dropped + len(self.lines), "result": self.result, "error": self.error,
            "progress": self.progress, "stop_requested": self.stop,
        }


_job: Job | None = None
_job_lock = threading.Lock()


def start_job(kind: str, fn) -> Job:
    global _job
    with _job_lock:
        if _job and _job.running:
            raise RuntimeError(f"'{_job.kind}' is still running: wait for it or stop it")
        job = Job(kind)
        _job = job

    def run():
        try:
            job.result = fn(job)
        except Exception as exc:  # noqa: BLE001
            job.error = str(exc)
            job.log(f"ERROR: {exc}")
            traceback.print_exc()
        finally:
            job.running = False
            events.bump_job()
            events.bump()

    threading.Thread(target=run, daemon=True).start()
    events.bump_job()
    return job


def full_sync(job: Job) -> dict:
    counts = sheets.import_sheets()
    job.log("Sheets imported: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    found = gmail.sync(job.log)
    analysis = ai.analyze_pending(job.log, lambda: job.stop)
    return {"sheets": counts, "gmail": found, "analysis": analysis}


def auto_sync_loop() -> None:
    minutes = config._int("TRACKER_AUTO_SYNC_MIN", 30)
    if minutes <= 0:
        return
    while True:
        time.sleep(minutes * 60)
        try:
            start_job("sync", full_sync)
        except RuntimeError:
            pass  # something else is running; try next round


# ----------------------------- queries ----------------------------- #
POSITIVE = ("interested", "interviewing", "offer")
REPLIED_SQL = f"(reply_count > 0 OR status IN ('replied','interested','interviewing','offer'))"


def cold_cutoff() -> str:
    return (datetime.now(timezone.utc) - timedelta(days=config.COLD_DAYS)).isoformat()


VIEWS = {
    "all": ("1=1", []),
    "needs_action": ("needs_action = 1", []),
    "replies": (REPLIED_SQL, []),
    "positive": ("status IN ('interested','interviewing','offer')", []),
    "cold": ("status = 'followup_sent' AND (last_sent_at IS NULL OR last_sent_at < ?)", ["cutoff"]),
    "awaiting_followup": ("status = 'email_sent'", []),
    "dead": ("status IN ('dead_end','bounced')", []),
    "bounced": ("delivery LIKE 'bounced%'", []),
    "not_contacted": ("status = 'null'", []),
}
SORTS = {
    "company": "company COLLATE NOCASE", "name": "name COLLATE NOCASE", "email": "email",
    "status": "status", "last_sent_at": "last_sent_at", "last_reply_at": "last_reply_at",
    "sheet": "sheet, row_idx", "score": "score",
}


def where_clause(q: dict) -> tuple[str, list]:
    view = q.get("view", "all")
    cond, params = VIEWS.get(view, VIEWS["all"])
    where, args = [cond], [cold_cutoff() if p == "cutoff" else p for p in params]
    if q.get("status"):
        where.append("status = ?")
        args.append(q["status"])
    if q.get("sheet"):
        where.append("sheet = ?")
        args.append(q["sheet"])
    if q.get("delivery"):
        where.append("delivery LIKE ?")
        args.append(q["delivery"] + ("%" if q["delivery"] == "bounced" else ""))
    if q.get("variant"):
        where.append("variant = ?")
        args.append(q["variant"])
    if q.get("category"):
        where.append("category = ?")
        args.append(q["category"])
    if q.get("q"):
        where.append("(email LIKE ? OR name LIKE ? OR company LIKE ? OR summary LIKE ?)")
        args += [f"%{q['q']}%"] * 4
    return " AND ".join(where), args


def list_contacts(q: dict) -> dict:
    where, args = where_clause(q)
    sort = SORTS.get(q.get("sort", ""), None)
    if sort is None:
        sort = "last_reply_at" if q.get("view") in ("needs_action", "replies", "positive") else "sheet, row_idx"
        desc = q.get("view") in ("needs_action", "replies", "positive")
    else:
        desc = q.get("dir") == "desc"
    order = f"{sort} {'DESC' if desc else 'ASC'}" + (" NULLS LAST" if desc else "")
    page = max(0, int(q.get("page", 0) or 0))
    with db.connect() as con:
        total = con.execute(f"SELECT COUNT(*) FROM contacts WHERE {where}", args).fetchone()[0]
        rows = con.execute(
            f"""SELECT email, name, company, sheet, row_idx, status, status_source, csv_pending, sent_count, last_sent_at,
                       reply_count, last_reply_at, needs_action, category, sentiment, score, summary, next_action,
                       delivery, delivery_detail, variant
                FROM contacts WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?""",
            args + [PAGE, page * PAGE],
        ).fetchall()
    return {"total": total, "page": page, "page_size": PAGE, "rows": [dict(r) for r in rows]}


def contact_detail(email: str) -> dict:
    email = email.lower()
    with db.connect() as con:
        c = con.execute("SELECT * FROM contacts WHERE email=?", (email,)).fetchone()
        if c is None:
            raise KeyError(email)
        msgs = con.execute(
            """SELECT msgid, direction, date, from_addr, to_addrs, subject, body, bounce_kind, bounce_detail
               FROM messages WHERE contact_email=? ORDER BY date""",
            (email,),
        ).fetchall()
        draft = con.execute("SELECT subject, body, updated_at FROM drafts WHERE contact_email=?", (email,)).fetchone()
        sent = con.execute(
            "SELECT kind, variant, subject, body, sent_at, mode FROM sent_emails WHERE contact_email=? ORDER BY id DESC", (email,)
        ).fetchall()
    return {
        "contact": dict(c), "messages": [dict(m) for m in msgs], "draft": dict(draft) if draft else None,
        "sent_emails": [dict(s) for s in sent],
    }


def week_start(d: datetime) -> datetime:
    d = d.astimezone(timezone.utc)
    return (d - timedelta(days=d.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)


_stats_cache: dict = {"key": None, "value": None}
_stats_lock = threading.Lock()


def stats() -> dict:
    """Cached per data version: many tabs/components asking at once cost one query."""
    key = events.snapshot()["data"]
    with _stats_lock:
        if _stats_cache["key"] == key and _stats_cache["value"] is not None:
            return _stats_cache["value"]
        value = _stats()
        _stats_cache.update(key=key, value=value)
        return value


def _stats() -> dict:
    with db.connect() as con:
        one = lambda sql, *a: con.execute(sql, a).fetchone()[0]  # noqa: E731
        by_status = {r[0]: r[1] for r in con.execute("SELECT status, COUNT(*) FROM contacts GROUP BY status")}
        by_sheet = [
            dict(r) for r in con.execute(
                f"""SELECT sheet, COUNT(*) AS total, SUM(status!='null') AS contacted, SUM({REPLIED_SQL}) AS replied,
                           SUM(status IN ('interested','interviewing','offer')) AS positive
                    FROM contacts GROUP BY sheet ORDER BY sheet"""
            )
        ]
        total = one("SELECT COUNT(*) FROM contacts")
        contacted = one("SELECT COUNT(*) FROM contacts WHERE status != 'null'")
        replied = one(f"SELECT COUNT(*) FROM contacts WHERE {REPLIED_SQL}")
        human_replied = one(f"SELECT COUNT(*) FROM contacts WHERE {REPLIED_SQL} AND COALESCE(category,'') NOT IN ('auto_reply','bounce')")
        cold = one(
            "SELECT COUNT(*) FROM contacts WHERE status='followup_sent' AND (last_sent_at IS NULL OR last_sent_at < ?)",
            cold_cutoff(),
        )
        needs_action = one("SELECT COUNT(*) FROM contacts WHERE needs_action=1")
        categories = [dict(r) for r in con.execute(
            "SELECT category, COUNT(*) AS n FROM contacts WHERE category IS NOT NULL GROUP BY category ORDER BY n DESC"
        )]
        recent = [dict(r) for r in con.execute(
            """SELECT email, name, company, status, category, sentiment, summary, last_reply_at, needs_action
               FROM contacts WHERE last_reply_at IS NOT NULL ORDER BY last_reply_at DESC LIMIT 8"""
        )]
        # weekly activity: from the first synced email (at most a year back, at least 12 weeks) to this week
        this_week = week_start(datetime.now(timezone.utc))
        first = con.execute("SELECT MIN(date) FROM messages WHERE direction IN ('out','in')").fetchone()[0]
        n_weeks = 12
        if first:
            n_weeks = min(52, max(12, (this_week - week_start(datetime.fromisoformat(first))).days // 7 + 1))
        start = this_week - timedelta(weeks=n_weeks - 1)
        weeks = [(start + timedelta(weeks=i)) for i in range(n_weeks)]
        counts = {w.date().isoformat(): {"out": 0, "in": 0} for w in weeks}
        for r in con.execute(
            "SELECT direction, date FROM messages WHERE date >= ? AND direction IN ('out','in')", (start.isoformat(),)
        ):
            try:
                key = week_start(datetime.fromisoformat(r["date"])).date().isoformat()
            except (TypeError, ValueError):
                continue
            if key in counts:
                counts[key][r["direction"]] += 1
        # style comparison: only contacts whose first email went out with a recorded style
        variants = [dict(r) for r in con.execute(
            """SELECT variant,
                      COUNT(*) AS sent,
                      SUM(delivery LIKE 'bounced%') AS bounced,
                      SUM(last_reply_at > variant_at AND COALESCE(category,'') NOT IN ('auto_reply','bounce')) AS replied,
                      SUM(status IN ('interested','interviewing','offer')) AS positive,
                      SUM(status = 'dead_end') AS dead_end,
                      SUM(status = 'followup_sent') AS followed_up
               FROM contacts WHERE variant IS NOT NULL GROUP BY variant ORDER BY variant"""
        )]
        # only contacts in the current round (Status not reset to null), so it adds up to "Contacted"
        deliveries = {
            r[0] or "not_sent": r[1]
            for r in con.execute("SELECT delivery, COUNT(*) FROM contacts WHERE status != 'null' GROUP BY delivery")
        }
        meta = {k: db.get_meta(con, k) for k in ("synced_at", "imported_at")}
        oldest = one("SELECT MIN(date) FROM messages")
        active_batches = one(f"SELECT COUNT(*) FROM batches WHERE status IN {scheduler.ACTIVE}")
    return {
        "total": total, "contacted": contacted, "replied": replied, "human_replied": human_replied,
        "reply_rate": (human_replied / contacted) if contacted else 0,
        "positive": sum(by_status.get(s, 0) for s in POSITIVE),
        "interviewing": by_status.get("interviewing", 0), "offer": by_status.get("offer", 0),
        "dead_end": by_status.get("dead_end", 0), "bounced": by_status.get("bounced", 0),
        "awaiting_followup": by_status.get("email_sent", 0), "followup_sent": by_status.get("followup_sent", 0),
        "cold": cold, "needs_action": needs_action, "not_contacted": by_status.get("null", 0),
        "by_status": by_status, "by_sheet": by_sheet, "categories": categories, "recent": recent,
        "weekly": [{"week": k, **v} for k, v in counts.items()], "oldest_message": oldest, "delivery": deliveries, "variants": variants,
        "active_batches": active_batches, **meta,
    }


def list_batches() -> list[dict]:
    with db.connect() as con:
        out = []
        for r in con.execute("SELECT * FROM batches ORDER BY id DESC LIMIT 100"):
            b = dict(r)
            b["counts"] = scheduler.counts(con, b["id"])
            nxt = con.execute(
                "SELECT MIN(send_at), MAX(send_at) FROM batch_emails WHERE batch_id=? AND status='written'", (b["id"],)
            ).fetchone()
            b["next_at"], b["last_at"] = nxt[0], nxt[1]
            b["last_sent_at"] = con.execute("SELECT MAX(sent_at) FROM batch_emails WHERE batch_id=?", (b["id"],)).fetchone()[0]
            out.append(b)
    return out


def batch_detail(batch_id: int, since: int = 0) -> dict:
    """The batch, its emails (without bodies: open one to read it) and log lines after id `since`."""
    with db.connect() as con:
        b = con.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
        if b is None:
            raise KeyError(f"batch {batch_id}")
        emails = [dict(r) for r in con.execute(
            """SELECT id, contact_email, row, name, company, variant, subject, status, send_at, sent_at, error
               FROM batch_emails WHERE batch_id=? ORDER BY COALESCE(send_at, '9'), row, id""",
            (batch_id,),
        )]
        log = [dict(r) for r in con.execute(
            "SELECT id, ts, line FROM batch_log WHERE batch_id=? AND id>? ORDER BY id DESC LIMIT 2000", (batch_id, since)
        )][::-1]
        counts = scheduler.counts(con, batch_id)
    return {**dict(b), "counts": counts, "emails": emails, "log": log, "min_gap": scheduler.MIN_GAP}


def batch_email(email_id: int) -> dict:
    with db.connect() as con:
        r = con.execute("SELECT * FROM batch_emails WHERE id=?", (email_id,)).fetchone()
    if r is None:
        raise KeyError(f"email {email_id}")
    e = dict(r)
    e["html"] = (
        es.render_email_html(e["body"].replace("{", "{{").replace("}", "}}"), name=es.format_name(e["name"]),
                             company=es.format_company(e["company"]))
        if e["body"] else None
    )
    return e


def settings() -> dict:
    return {
        "gmail": config.GMAIL_ADDRESS, "test_email": es.TEST_EMAIL,
        "env_test_mode": es.TEST_MODE, "env_dry_run": es.DRY_RUN,
        "default_subject": es.DEFAULT_SUBJECT, "followup_subject": es.FOLLOWUP_SUBJECT,
        "resume": es.RESUME_ATTACHMENT_PATH, "openai": llm.available(),
        "sheets": list(config.SHEETS), "statuses": config.STATUSES, "categories": ai.CATEGORIES + ["bounce"],
        "cold_days": config.COLD_DAYS, "followup_after_days": config.FOLLOWUP_AFTER_DAYS,
        "batch_size": es.BATCH_SIZE, "delivery_labels": delivery.STATE_LABELS,
    }


# ----------------------------- HTTP ----------------------------- #
class Handler(BaseHTTPRequestHandler):
    server_version = "OutreachTracker"

    def log_message(self, fmt, *args):  # quiet
        pass

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data, code: int = 200) -> None:
        self._send(code, json.dumps(data, default=str).encode(), "application/json; charset=utf-8")

    def do_GET(self):  # noqa: N802
        if not self._host_ok():
            return self._send(403, b"forbidden", "text/plain")
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            if url.path == "/api/events":
                return self._events()
            if url.path == "/api/stats":
                return self._json(stats())
            if url.path == "/api/settings":
                return self._json(settings())
            if url.path == "/api/contacts":
                return self._json(list_contacts(q))
            if url.path == "/api/contact":
                return self._json(contact_detail(q.get("email", "")))
            if url.path == "/api/job":
                return self._json(_job.as_dict(int(q.get("since", 0))) if _job else None)
            if url.path == "/api/styles":
                return self._json(writer.styles(enabled_only=False))
            if url.path == "/api/targets":
                days = q.get("followup_days")
                rows = mailer.eligible(
                    q["sheet"], q.get("mode", "send"), None if days in (None, "") else int(days),
                    int(q["start_row"]) if q.get("start_row") else None,
                )
                limit = int(q.get("limit") or 0)
                return self._json({"available": len(rows), "targets": rows[:limit]})
            if url.path == "/api/eligible":
                return self._json({s: {m: len(mailer.eligible(s, m)) for m in ("send", "followup")} for s in config.SHEETS})
            if url.path == "/api/batches":
                return self._json(list_batches())
            if url.path == "/api/batch":
                return self._json(batch_detail(int(q["id"]), int(q.get("since") or 0)))
            if url.path == "/api/batch_email":
                return self._json(batch_email(int(q["id"])))
            if url.path == "/api/quality":
                return self._json(quality.email_quality())
            if url.path == "/api/enricher/overview":
                return self._json(finder.overview())
            if url.path == "/api/enricher/contacts":
                return self._json(finder.contacts(q.get("view", "verified"), q.get("q", ""), int(q.get("page") or 1)))
            if url.path == "/api/enricher/profile":
                return self._json(finder.profile_view())
            if url.path == "/api/enricher/settings":
                return self._json(finder.settings_view())
            if url.path == "/api/preview":
                subject, body = mailer.preview(q.get("mode", "send"), q.get("email"), q.get("sheet"), q.get("style", "original"))
                return self._json({"subject": subject, "html": body})
            return self._static(url.path)
        except KeyError as exc:
            return self._json({"error": f"not found: {exc}"}, 404)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            return self._json({"error": str(exc)}, 500)

    def _events(self) -> None:
        """Server-Sent Events: one message whenever data or the running job changes."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache, no-store, no-transform")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        state = events.snapshot()
        try:
            self.wfile.write(f"data: {json.dumps(state)}\n\n".encode())
            self.wfile.flush()
            while True:
                new = events.wait(state)
                if new == state:
                    self.wfile.write(b": keepalive\n\n")
                else:
                    time.sleep(0.25)  # coalesce bursts (e.g. a sync touching many rows)
                    state = events.snapshot()
                    self.wfile.write(f"data: {json.dumps(state)}\n\n".encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return

    def _static(self, path: str):
        root = config.STATIC.resolve()
        if not root.exists():
            msg = b"UI not built yet: run  npm install && npm run build  in tracker/web  (tracker.bat does this)"
            return self._send(503, msg, "text/plain; charset=utf-8")
        rel = path.lstrip("/")
        file = (root / rel).resolve()
        if file.is_dir():
            file = file / "index.html"
        elif not file.exists() and (root / f"{rel}.html").exists():
            file = (root / f"{rel}.html").resolve()
        if (root not in file.parents and file != root) or not file.is_file():
            file = root / "404.html"
            if not file.is_file():
                return self._send(404, b"not found", "text/plain")
        ctype = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        return self._send(200, file.read_bytes(), ctype)

    def do_POST(self):  # noqa: N802
        # Custom header + host check: a web page you visit cannot drive this API (no CORS, no DNS rebinding).
        if not self._host_ok() or self.headers.get("X-Tracker") != "1":
            return self._send(403, b"forbidden", "text/plain")
        url = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}") if length else {}
        try:
            return self._json(self._post(url.path, body))
        except RuntimeError as exc:
            return self._json({"error": str(exc)}, 409)
        except KeyError as exc:
            return self._json({"error": f"not found: {exc}"}, 404)
        except ValueError as exc:
            return self._json({"error": str(exc)}, 400)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            return self._json({"error": str(exc)}, 500)

    def _post(self, path: str, b: dict):
        if path.startswith("/api/enricher/"):
            return self._finder_post(path.rsplit("/", 1)[-1], b)
        if path == "/api/sync":
            return start_job("sync", full_sync).as_dict()
        if path == "/api/import":
            return {"sheets": sheets.import_sheets()}
        if path == "/api/analyze_pending":
            return start_job("analyze", lambda j: ai.analyze_pending(j.log, lambda: j.stop)).as_dict()
        if path == "/api/job/stop":
            if _job:
                _job.stop = True
            return {"ok": True}
        if path == "/api/status":
            status = b.get("status")
            if status not in config.STATUSES:
                raise ValueError(f"unknown status {status}")
            emails = b.get("emails") or []
            if b.get("filter"):
                where, args = where_clause(b["filter"])
                with db.connect() as con:
                    emails = [r[0] for r in con.execute(f"SELECT email FROM contacts WHERE {where}", args)]
            errors = sheets.set_status(emails, status, source="manual")
            return {"changed": len(emails), "errors": errors}
        if path == "/api/notes":
            with db.connect() as con:
                con.execute("UPDATE contacts SET notes=?, updated_at=? WHERE email=?", (b.get("notes", ""), db.now(), b["email"].lower()))
            events.bump()
            return {"ok": True}
        if path == "/api/handled":
            with db.connect() as con:
                con.execute("UPDATE contacts SET needs_action=? WHERE email=?", (0 if b.get("handled", True) else 1, b["email"].lower()))
            events.bump()
            return {"ok": True}
        if path == "/api/analyze":
            ai.reset([b["email"].lower()])
            result = ai.analyze(b["email"])
            with db.connect() as con:
                delivery.refresh(con)
            return result
        if path == "/api/add_contact":
            sheets.add_contact(b["sheet"], b.get("name", ""), b.get("company", ""), b["email"])
            return {"ok": True}
        if path == "/api/draft":
            with db.connect() as con:
                con.execute(
                    """INSERT INTO drafts(contact_email, subject, body, updated_at) VALUES(?,?,?,?)
                       ON CONFLICT(contact_email) DO UPDATE SET subject=excluded.subject, body=excluded.body, updated_at=excluded.updated_at""",
                    (b["email"].lower(), b.get("subject", ""), b.get("body", ""), db.now()),
                )
            return {"ok": True}
        if path == "/api/reply":
            if not (b.get("body") or "").strip():
                raise ValueError("empty reply")
            return mailer.send_reply(b["email"], b.get("subject", ""), b["body"], live=bool(b.get("live")), test=bool(b.get("test")))
        if path == "/api/campaign":
            sheet, mode = b["sheet"], b["mode"]
            if sheet not in config.SHEETS or mode not in ("send", "followup"):
                raise ValueError("bad sheet or mode")
            live, test = bool(b.get("live")), bool(b.get("test"))
            subject = b.get("subject") or (es.DEFAULT_SUBJECT if mode == "send" else es.FOLLOWUP_SUBJECT)
            limit = int(b.get("limit") or 0)
            days = b.get("followup_days")
            style = b.get("style") or "original"
            start_row = int(b["start_row"]) if b.get("start_row") else None
            if style != "mix":
                writer.style(style)  # validates
            return start_job(
                "campaign",
                lambda j: mailer.run_campaign(
                    sheet, mode, limit, live, test, subject, None if days in (None, "") else int(days), j.log, lambda: j.stop,
                    style=style, start_row=start_row,
                    progress=lambda **kw: (j.progress.update(kw), events.bump_job()),
                ),
            ).as_dict()
        if path == "/api/batch/create":
            style = b.get("style") or "original"
            if style != "mix":
                writer.style(style)  # validates
            if b.get("mode") == "live" and not b.get("confirm"):
                raise ValueError("live batches need confirm=true")
            days = b.get("followup_days")
            bid = scheduler.create(
                b["sheet"], b.get("kind", "send"), int(b.get("limit") or 0), style, b.get("subject") or "", b.get("mode", "dry"),
                start_row=int(b["start_row"]) if b.get("start_row") else None,
                followup_days=None if days in (None, "") else int(days),
                scheduled_at=b.get("scheduled_at") or None,
                window_min=float(b["window_min"]) if b.get("window_min") else None,
                name=b.get("name") or "",
            )
            return {"id": bid}
        if path == "/api/batch/schedule":
            return scheduler.plan(int(b["id"]), b["scheduled_at"], float(b.get("window_min") or 1))
        if path == "/api/batch/send_now":
            return scheduler.send_now(int(b["id"]), float(b["window_min"]) if b.get("window_min") else None)
        if path in ("/api/batch/pause", "/api/batch/resume", "/api/batch/cancel"):
            getattr(scheduler, path.rsplit("/", 1)[1])(int(b["id"]))
            return {"ok": True}
        if path == "/api/batch_email/update":
            scheduler.update_email(int(b["id"]), b.get("subject", ""), b.get("body", ""))
            return {"ok": True}
        if path == "/api/batch_email/skip":
            scheduler.skip_email(int(b["id"]))
            return {"ok": True}
        if path == "/api/batch_email/regenerate":
            scheduler.regenerate_email(int(b["id"]))
            return batch_email(int(b["id"]))
        raise KeyError(path)


def _finder_post(self, action: str, b: dict):
    """The contact finder's controls (see tracker/enricher_bridge.py)."""
    if action == "start":
        return finder.start_pipeline()
    if action == "stop":
        return finder.stop_pipeline()
    if action == "restart":
        finder.stop_pipeline()
        return {"ok": True, "note": "stopping; start again when the status shows Stopped"}
    if action == "pause":
        return finder.set_paused(b.get("stage", "all"), bool(b.get("paused", True)))
    if action == "discover":
        return finder.discover_now(b["source"])
    if action == "contact":
        return finder.contact_action(int(b["id"]), b["action"])
    if action == "profile":
        return finder.save_profile(b)
    if action == "settings":
        return finder.save_settings(b)
    if action == "action":
        name = b["name"]
        return start_job(f"finder:{name}", lambda j: finder.run_action(name, j.log, lambda: j.stop)).as_dict()
    raise KeyError(action)


Handler._finder_post = _finder_post


def serve(port: int) -> ThreadingHTTPServer:
    ThreadingHTTPServer.daemon_threads = True  # open live-update streams must not block Ctrl+C
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    if config._int("TRACKER_NO_BACKGROUND", 0):
        # a second copy of the server (testing / a spare window) must never sync or send on its own
        print("background sync and scheduled sending are OFF (TRACKER_NO_BACKGROUND=1)", flush=True)
        return httpd
    threading.Thread(target=auto_sync_loop, daemon=True).start()
    scheduler.start()  # writes drafts and sends scheduled batches in the background
    finder.autostart_if_enabled()
    return httpd
