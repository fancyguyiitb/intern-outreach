"""Scheduled batches: write every email now (AI drafts you can review), send them later.

Life of a batch:
  preparing -> (all drafts written) -> ready / scheduled -> sending -> done
  paused (by you, Gmail's daily limit or 5 failures in a row) and cancelled can happen any time.

Sending is spread over a window: N emails over W minutes means one slot of W/N minutes each, and every
email gets a random moment inside the first 80% of its slot (jitter), never closer than MIN_GAP seconds
to the previous one. If the computer was off or asleep at the planned time, the batch resumes when the
tracker starts again, still spaced out: overdue emails never go out in a burst.

Everything lives in the DB (batches, batch_emails, batch_log), so a restart loses nothing. A background
loop (started by the server) runs preparation and sending, and keeps Windows from idle-sleeping while a
batch is waiting or sending.
"""
from __future__ import annotations

import random
import smtplib
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import email_sender as es

from . import config, db, events, mailer, sheets

MIN_GAP = config._int("TRACKER_MIN_GAP_SEC", 20)          # never two sends closer than this
MAX_CONSECUTIVE_FAILURES = 5
ACTIVE = ("preparing", "ready", "scheduled", "sending", "paused")

_threads: dict[tuple[int, str], threading.Thread] = {}
_lock = threading.Lock()


# ----------------------------------------------------------------------------- helpers
def now() -> datetime:
    return datetime.now(timezone.utc)


def iso(d: datetime) -> str:
    return d.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse(s: str | None) -> datetime | None:
    if not s:
        return None
    d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def blog(batch_id: int, line: str) -> None:
    """Append to the batch's own log (shown live on the Scheduled page)."""
    stamp = datetime.now().strftime("%d %b %H:%M:%S")
    with db.connect() as con:
        con.execute("INSERT INTO batch_log(batch_id, ts, line) VALUES(?,?,?)", (batch_id, stamp, line))
    print(f"[batch {batch_id}] {line}", flush=True)
    events.bump_job()


def set_batch(batch_id: int, **fields) -> None:
    cols = ", ".join(f"{k}=?" for k in fields)
    with db.connect() as con:
        con.execute(f"UPDATE batches SET {cols} WHERE id=?", (*fields.values(), batch_id))
    events.bump()


def get_batch(batch_id: int) -> dict:
    with db.connect() as con:
        r = con.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
    if r is None:
        raise KeyError(f"batch {batch_id}")
    return dict(r)


def counts(con, batch_id: int) -> dict:
    out = {s: 0 for s in ("pending", "written", "sent", "failed", "skipped", "cancelled")}
    for r in con.execute("SELECT status, COUNT(*) FROM batch_emails WHERE batch_id=? GROUP BY status", (batch_id,)):
        out[r[0]] = r[1]
    out["total"] = sum(out.values())
    return out


# ----------------------------------------------------------------------------- create / plan
def create(
    sheet: str, kind: str, limit: int, style: str, subject: str, mode: str,
    start_row: int | None = None, followup_days: int | None = None,
    scheduled_at: str | None = None, window_min: float | None = None, name: str = "",
) -> int:
    if sheet not in config.SHEETS or kind not in ("send", "followup") or mode not in ("live", "test", "dry"):
        raise ValueError("bad sheet, kind or mode")
    targets = mailer.eligible(sheet, kind, followup_days, start_row)[: max(0, limit)]
    if not targets:
        raise ValueError("no contacts are ready for this batch")
    variants = mailer.pick_variants(targets, style, kind)
    with db.connect() as con:
        cur = con.execute(
            """INSERT INTO batches(created_at, name, sheet, kind, style, subject, mode, status, scheduled_at, window_min)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (db.now(), name or f"{len(targets)} {'first emails' if kind == 'send' else 'follow-ups'} Â· {sheet}",
             sheet, kind, style, subject, mode, "preparing", scheduled_at, window_min),
        )
        batch_id = cur.lastrowid
        con.executemany(
            """INSERT INTO batch_emails(batch_id, contact_email, row, name, company, variant, status)
               VALUES(?,?,?,?,?,?, 'pending')""",
            [(batch_id, t["email"], t["row"], t["name"], t["company"], v) for t, v in zip(targets, variants)],
        )
    blog(batch_id, f"Created: {len(targets)} contacts, sheet rows {targets[0]['row']}-{targets[-1]['row']} of {sheet}, "
                   f"style {style}, mode {mode}.")
    if scheduled_at:
        plan(batch_id, scheduled_at, window_min or default_window(len(targets)))
    events.bump()
    return batch_id


def default_window(n: int) -> float:
    """About a minute per email on average (min gap is MIN_GAP): calm, human-like pacing."""
    return max(1.0, float(n))


def plan(batch_id: int, start_iso: str, window_min: float) -> dict:
    """Give every unsent email a send time: one slot each across the window, random point in the slot."""
    start = parse(start_iso)
    if start is None:
        raise ValueError("pick a start time")
    with db.connect() as con:
        rows = [r[0] for r in con.execute(
            "SELECT id FROM batch_emails WHERE batch_id=? AND status IN ('pending','written','failed') ORDER BY row, id",
            (batch_id,),
        )]
        n = len(rows)
        if not n:
            raise ValueError("nothing left to send in this batch")
        window = max(float(window_min), n * MIN_GAP / 60)  # cannot be tighter than the minimum gap
        slot = window * 60 / n
        t = start
        updates = []
        for i, eid in enumerate(rows):
            at = start + timedelta(seconds=i * slot + random.uniform(0, slot * 0.8))
            if at < t:
                at = t
            updates.append((iso(at), eid))
            t = at + timedelta(seconds=MIN_GAP)
        con.executemany("UPDATE batch_emails SET send_at=?, status=CASE status WHEN 'failed' THEN 'written' ELSE status END WHERE id=?", updates)
        b = con.execute("SELECT status FROM batches WHERE id=?", (batch_id,)).fetchone()
        if b["status"] in ("done", "cancelled"):
            raise ValueError(f"this batch is {b['status']}")
        status = b["status"] if b["status"] == "preparing" else "scheduled"
        con.execute("UPDATE batches SET scheduled_at=?, window_min=?, status=?, note=NULL WHERE id=?",
                    (iso(start), window, status, batch_id))
    last = updates[-1][0]
    blog(batch_id, f"Scheduled {n} emails: first at {_local(start)}, last by {_local(parse(last))} "
                   f"(spread over {window:.0f} min, about {window * 60 / n:.0f}s apart, with jitter).")
    events.bump()
    return {"first": iso(start), "last": last, "window_min": window}


def _local(d: datetime | None) -> str:
    return d.astimezone().strftime("%a %d %b %H:%M:%S") if d else "?"


# ----------------------------------------------------------------------------- preparation (AI writing)
def _write_one(batch: dict, e: dict) -> tuple[str, str, str]:
    """-> (subject, markdown body with real braces, variant actually used)."""
    from . import writer

    first, comp = es.format_name(e["name"]), es.format_company(e["company"])
    if e["variant"] != writer.CONTROL:
        for attempt in range(3):
            if attempt:
                time.sleep(4 * attempt)
            try:
                s, body = writer.compose(batch["kind"], e["variant"], e["name"], e["company"])
                return s, body.replace("{{", "{").replace("}}", "}"), e["variant"]
            except Exception as exc:  # noqa: BLE001
                blog(batch["id"], f"  [WARN] AI writing failed for row {e['row']} (try {attempt + 1}/3): {str(exc)[:120]}")
        blog(batch["id"], f"  [WARN] row {e['row']}: using the original template instead")
    tpl = es.MAIN_EMAIL_TEMPLATE if batch["kind"] == "send" else es.FOLLOWUP_EMAIL_TEMPLATE
    subject = batch["subject"] or (es.DEFAULT_SUBJECT if batch["kind"] == "send" else es.FOLLOWUP_SUBJECT)
    return subject, tpl.format(name=first, company=comp, resume_link=es.RESUME_LINK), writer.CONTROL


def prepare(batch_id: int) -> None:
    batch = get_batch(batch_id)
    with db.connect() as con:
        todo = [dict(r) for r in con.execute(
            "SELECT * FROM batch_emails WHERE batch_id=? AND status='pending' ORDER BY row, id", (batch_id,)
        )]
        total = counts(con, batch_id)["total"]
    if todo:
        blog(batch_id, f"Writing {len(todo)} drafts ({total - len(todo)} already done), 4 at a time ...")
    t0 = time.time()

    def one(e: dict):
        if get_batch(batch_id)["status"] in ("cancelled",):
            return
        s, body, v = _write_one(batch, e)
        with db.connect() as con:
            con.execute(
                "UPDATE batch_emails SET subject=?, body=?, variant=?, status='written' WHERE id=? AND status='pending'",
                (s, body, v, e["id"]),
            )
            done = con.execute("SELECT COUNT(*) FROM batch_emails WHERE batch_id=? AND status!='pending'", (batch_id,)).fetchone()[0]
        blog(batch_id, f"  Draft {done}/{total} Â· row {e['row']} Â· {e['company'] or '-'} Â· {v}: \"{s}\"")
        events.bump()

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(one, todo))

    b = get_batch(batch_id)
    with db.connect() as con:
        c = counts(con, batch_id)
    if b["status"] == "cancelled" or c["pending"]:
        return  # cancelled, or interrupted: the loop picks it up again
    if todo:
        blog(batch_id, f"All {c['total'] - c['cancelled']} drafts written in {time.time() - t0:.0f}s. Review or edit them any time before they send.")
    if b["status"] != "preparing":
        return  # already scheduled / sending / paused: leave it alone
    if b["scheduled_at"]:
        set_batch(batch_id, status="scheduled")
        blog(batch_id, f"Waiting for {_local(parse(b['scheduled_at']))}.")
    else:
        set_batch(batch_id, status="ready")
        blog(batch_id, "Ready. Pick a date and time to schedule it.")


# ----------------------------------------------------------------------------- sending
def _still_eligible(kind: str, email: str) -> str | None:
    """None if the contact may still get this email, else the reason to skip it."""
    with db.connect() as con:
        c = con.execute("SELECT status FROM contacts WHERE email=?", (email,)).fetchone()
    want = "null" if kind == "send" else "email_sent"
    if c is None:
        return "no longer in the sheets"
    if c["status"] != want:
        return f"status is now '{c['status']}'"
    return None


def _smtp_ok(smtp: smtplib.SMTP | None) -> bool:
    if smtp is None:
        return False
    try:
        return smtp.noop()[0] == 250
    except Exception:  # noqa: BLE001
        return False


def send(batch_id: int) -> None:
    from . import writer

    batch = get_batch(batch_id)
    live, test = batch["mode"] in ("live", "test"), batch["mode"] == "test"
    attachment = es.RESUME_ATTACHMENT_PATH if batch["kind"] == "send" else None
    new_status = "email_sent" if batch["kind"] == "send" else "followup_sent"
    with db.connect() as con:
        first = con.execute("SELECT MIN(send_at) FROM batch_emails WHERE batch_id=? AND status='written'", (batch_id,)).fetchone()[0]
        c = counts(con, batch_id)
    late = (now() - parse(first)).total_seconds() if first else 0
    if late > 300 and not c["pending"]:
        # the tracker / PC was off at the planned time: keep the planned pace from now instead of catching up
        per = (batch["window_min"] or default_window(c["total"])) / max(1, c["total"])
        blog(batch_id, f"{late / 60:.0f} min behind plan (the tracker was not running): re-spacing the remaining {c['written']} emails from now.")
        plan(batch_id, iso(now() + timedelta(seconds=30)), max(1.0, per * c["written"]))
        return
    blog(batch_id, f"Sending started (mode: {mailer.mode_label(live, test)}).")
    smtp: smtplib.SMTP | None = None
    last_sent: datetime | None = None
    fails = 0
    try:
        while True:
            b = get_batch(batch_id)
            if b["status"] != "sending":
                if b["status"] != "scheduled":  # scheduled = re-planned; the loop restarts sending when due
                    blog(batch_id, f"Sending stopped: batch is {b['status']}.")
                return
            with db.connect() as con:
                e = con.execute(
                    "SELECT * FROM batch_emails WHERE batch_id=? AND status='written' ORDER BY send_at, row LIMIT 1", (batch_id,)
                ).fetchone()
                c = counts(con, batch_id)
            if e is None:
                if c["pending"]:
                    time.sleep(5)  # drafts still being written
                    continue
                set_batch(batch_id, status="done")
                blog(batch_id, f"Done: {c['sent']} sent, {c['failed']} failed, {c['skipped']} skipped.")
                return
            e = dict(e)
            due = parse(e["send_at"]) or now()
            if last_sent is not None:
                # behind plan (drafts still being written, or catching up): keep about the planned pace
                slot = (b["window_min"] or default_window(c["total"])) * 60 / max(1, c["total"])
                gap = max(MIN_GAP, 0.5 * slot) + random.uniform(0, max(MIN_GAP, 0.5 * slot))
                due = max(due, last_sent + timedelta(seconds=gap))
            wait = (due - now()).total_seconds()
            if wait > 1:
                if wait > 90:
                    blog(batch_id, f"Next: row {e['row']} ({e['company'] or '-'}) at {_local(due)}.")
                while (due - now()).total_seconds() > 0:
                    if get_batch(batch_id)["status"] != "sending":
                        break
                    time.sleep(min(2.0, max(0.1, (due - now()).total_seconds())))
                continue  # re-read: the batch may have been paused or rescheduled meanwhile

            reason = _still_eligible(batch["kind"], e["contact_email"])
            if reason:
                with db.connect() as con:
                    con.execute("UPDATE batch_emails SET status='skipped', error=? WHERE id=?", (reason, e["id"]))
                blog(batch_id, f"Skipped row {e['row']} <{e['contact_email']}>: {reason}.")
                events.bump()
                continue

            to = es.TEST_EMAIL if test else e["contact_email"]
            first, comp = es.format_name(e["name"]), es.format_company(e["company"])
            try:
                if live and not _smtp_ok(smtp):
                    if smtp is not None:
                        blog(batch_id, "Reconnecting to Gmail ...")
                    smtp = mailer._smtp()
                html = es.render_email_html(e["body"].replace("{", "{{").replace("}", "}}"), name=first, company=comp)
                msg = es.create_message(es.GMAIL_ADDRESS, to, e["subject"], html, attachment)
                t0 = time.time()
                if live:
                    smtp.sendmail(es.GMAIL_ADDRESS, to, msg.as_string())  # type: ignore[union-attr]
                ok, err = True, None
            except Exception as exc:  # noqa: BLE001
                ok, err = False, str(exc)
                smtp = None

            sent_at = db.now()
            last_sent = now()
            with db.connect() as con:
                con.execute(
                    "UPDATE batch_emails SET status=?, sent_at=?, error=? WHERE id=?",
                    ("sent" if ok else "failed", sent_at if ok else None, err, e["id"]),
                )
                if ok:
                    con.execute(
                        "INSERT INTO sent_emails(contact_email, kind, variant, subject, body, sent_at, mode) VALUES(?,?,?,?,?,?,?)",
                        (e["contact_email"], batch["kind"], e["variant"], e["subject"], e["body"], sent_at, batch["mode"]),
                    )
                c = counts(con, batch_id)
            progress = f"{c['sent'] + c['failed'] + c['skipped']}/{c['total']}"
            if ok:
                fails = 0
                late = (now() - (parse(e["send_at"]) or now())).total_seconds()
                note = f" ({late / 60:.0f} min late: the tracker was not running)" if late > 300 else ""
                what = "Sent" if live else "Dry run, not sent:"
                blog(batch_id, f"{what} {progress} Â· row {e['row']} Â· {e['company'] or '-'} <{to}> Â· {e['variant']}{note}")
                if live and not test:
                    errs = sheets.set_status([e["contact_email"]], new_status, source="csv")
                    with db.connect() as con:
                        con.execute(
                            "UPDATE contacts SET last_sent_at=?, sent_count=sent_count+1, first_sent_at=COALESCE(first_sent_at, ?) WHERE email=?",
                            (sent_at, sent_at, e["contact_email"]),
                        )
                        if batch["kind"] == "send":
                            con.execute("UPDATE contacts SET variant=?, variant_at=? WHERE email=?",
                                        (e["variant"] or writer.CONTROL, sent_at, e["contact_email"]))
                    for x in errs:
                        blog(batch_id, f"  [WARN] {x}")
            else:
                fails += 1
                blog(batch_id, f"  [ERROR] row {e['row']} <{to}> not sent: {err[:200]}")
                low = (err or "").lower()
                if "5.4.5" in low or "sending limit" in low or "daily user sending" in low:
                    set_batch(batch_id, status="paused", note="Gmail's daily sending limit was reached. Resume tomorrow.")
                    blog(batch_id, "[ERROR] Gmail's daily sending limit was reached: batch paused. Resume it tomorrow.")
                    return
                if fails >= MAX_CONSECUTIVE_FAILURES:
                    set_batch(batch_id, status="paused", note=f"{fails} sends in a row failed: {err[:160]}")
                    blog(batch_id, f"[ERROR] {fails} sends in a row failed: batch paused. Check the errors, then resume.")
                    return
            events.bump()
    except Exception as exc:  # noqa: BLE001
        set_batch(batch_id, status="paused", note=f"error: {exc}")
        blog(batch_id, f"[ERROR] {exc}: batch paused.")
    finally:
        if smtp is not None:
            try:
                smtp.quit()
            except Exception:  # noqa: BLE001
                pass


# ----------------------------------------------------------------------------- controls
def pause(batch_id: int) -> None:
    b = get_batch(batch_id)
    if b["status"] in ("scheduled", "sending", "ready"):
        set_batch(batch_id, status="paused", note="Paused by you.")
        blog(batch_id, "Paused by you. Nothing more is sent until you resume.")


def resume(batch_id: int) -> None:
    """Continue: overdue emails are re-spaced from now on instead of going out at once."""
    b = get_batch(batch_id)
    if b["status"] != "paused":
        return
    with db.connect() as con:
        c = counts(con, batch_id)
        overdue = con.execute(
            "SELECT COUNT(*) FROM batch_emails WHERE batch_id=? AND status IN ('written','failed') AND (send_at IS NULL OR send_at < ?)",
            (batch_id, db.now()),
        ).fetchone()[0]
    if c["pending"] and not b["scheduled_at"]:
        set_batch(batch_id, status="preparing", note=None)
    elif not b["scheduled_at"]:
        set_batch(batch_id, status="ready", note=None)
    elif overdue:
        remaining = c["written"] + c["failed"]
        per = (b["window_min"] or default_window(remaining)) / max(1, c["total"])
        plan(batch_id, iso(now() + timedelta(seconds=30)), max(per * remaining, remaining * MIN_GAP / 60))
    else:
        set_batch(batch_id, status="scheduled", note=None)
    blog(batch_id, "Resumed.")


def cancel(batch_id: int) -> None:
    with db.connect() as con:
        n = con.execute(
            "UPDATE batch_emails SET status='cancelled' WHERE batch_id=? AND status IN ('pending','written','failed')", (batch_id,)
        ).rowcount
    set_batch(batch_id, status="cancelled")
    blog(batch_id, f"Cancelled: {n} unsent emails dropped; their contacts are free for other campaigns.")


def send_now(batch_id: int, window_min: float | None = None) -> dict:
    b = get_batch(batch_id)
    with db.connect() as con:
        c = counts(con, batch_id)
    remaining = c["written"] + c["pending"] + c["failed"]
    return plan(batch_id, iso(now() + timedelta(seconds=15)), window_min or b["window_min"] or default_window(remaining))


def update_email(email_id: int, subject: str, body: str) -> None:
    with db.connect() as con:
        r = con.execute("SELECT status, batch_id FROM batch_emails WHERE id=?", (email_id,)).fetchone()
        if r is None:
            raise KeyError(email_id)
        if r["status"] not in ("written", "failed"):
            raise ValueError(f"this email is {r['status']}: only unsent drafts can be edited")
        con.execute("UPDATE batch_emails SET subject=?, body=? WHERE id=?", (subject, body, email_id))
    blog(r["batch_id"], f"Draft #{email_id} edited by you.")


def skip_email(email_id: int) -> None:
    with db.connect() as con:
        r = con.execute("SELECT batch_id, row FROM batch_emails WHERE id=? AND status IN ('pending','written','failed')", (email_id,)).fetchone()
        if r is None:
            raise ValueError("only unsent emails can be removed")
        con.execute("UPDATE batch_emails SET status='cancelled', error='removed by you' WHERE id=?", (email_id,))
    blog(r["batch_id"], f"Row {r['row']} removed from the batch by you.")


def regenerate_email(email_id: int) -> None:
    with db.connect() as con:
        e = con.execute("SELECT * FROM batch_emails WHERE id=?", (email_id,)).fetchone()
    if e is None or e["status"] not in ("written", "failed"):
        raise ValueError("only unsent drafts can be rewritten")
    batch = get_batch(e["batch_id"])
    s, body, v = _write_one(batch, dict(e))
    with db.connect() as con:
        con.execute("UPDATE batch_emails SET subject=?, body=?, variant=?, status='written' WHERE id=?", (s, body, v, email_id))
    blog(batch["id"], f"Row {e['row']} rewritten: \"{s}\"")


# ----------------------------------------------------------------------------- background loop
def _keep_awake(on: bool) -> None:
    """Windows: stop idle sleep while a batch is waiting/sending (closing the lid still sleeps)."""
    if sys.platform != "win32":
        return
    import ctypes

    ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
    ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))


def _start(batch_id: int, what: str, fn) -> None:
    key = (batch_id, what)
    with _lock:
        t = _threads.get(key)
        if t and t.is_alive():
            return
        t = threading.Thread(target=fn, args=(batch_id,), daemon=True, name=f"batch-{batch_id}-{what}")
        _threads[key] = t
        t.start()


def loop() -> None:
    awake = None
    while True:
        try:
            with db.connect() as con:
                batches = [dict(r) for r in con.execute(f"SELECT id, status, scheduled_at FROM batches WHERE status IN {ACTIVE}")]
                pending = {r[0] for r in con.execute(
                    "SELECT DISTINCT batch_id FROM batch_emails WHERE status='pending'"
                )}
                written = {r[0] for r in con.execute(
                    "SELECT DISTINCT batch_id FROM batch_emails WHERE status='written'"
                )}
            for b in batches:
                if b["status"] == "preparing" or (b["id"] in pending and b["status"] in ("scheduled", "sending")):
                    _start(b["id"], "prepare", prepare)
                due = b["scheduled_at"] and parse(b["scheduled_at"]) <= now()
                if b["status"] == "preparing" and due and b["id"] in written:
                    set_batch(b["id"], status="sending")  # "start now": send drafts as they are written
                    b["status"] = "sending"
                if b["status"] == "scheduled" and due:
                    set_batch(b["id"], status="sending")
                    b["status"] = "sending"
                if b["status"] == "sending":
                    _start(b["id"], "send", send)
            want = any(b["status"] in ("preparing", "scheduled", "sending") for b in batches)
            if want != awake:
                _keep_awake(want)
                awake = want
        except Exception as exc:  # noqa: BLE001
            print(f"[scheduler] {exc}", flush=True)
        time.sleep(3)


def start() -> None:
    threading.Thread(target=loop, daemon=True, name="scheduler").start()
