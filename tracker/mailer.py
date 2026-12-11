"""Sending from the tracker: threaded replies to one contact, and bulk campaigns that reuse the emailer."""
from __future__ import annotations

import html
import random
import smtplib
import time
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formatdate, make_msgid
from typing import Callable

import email_sender as es

from . import config, db, events, sheets

Log = Callable[[str], None]


def mode_label(live: bool, test: bool) -> str:
    if not live:
        return "dry run (nothing is sent)"
    if test:
        return f"test (every email goes to {es.TEST_EMAIL or 'TEST_EMAIL'})"
    return "LIVE (real recipients)"


def _smtp() -> smtplib.SMTP:
    smtp = smtplib.SMTP(es.GMAIL_SMTP_HOST, es.GMAIL_SMTP_PORT, timeout=60)
    smtp.starttls()
    smtp.login(es.GMAIL_ADDRESS, es.GMAIL_APP_PASSWORD)
    return smtp


def _text_to_html(text: str) -> str:
    paras = [p.strip() for p in text.strip().split("\n\n") if p.strip()]
    body = "".join(f"<p style=\"margin:0 0 12px 0\">{html.escape(p).replace(chr(10), '<br>')}</p>" for p in paras)
    return f'<div style="font-family:Segoe UI,Arial,sans-serif;font-size:14px;line-height:1.55;color:#1f2937">{body}</div>'


def send_reply(email: str, subject: str, body: str, live: bool, test: bool) -> dict:
    """Reply in the contact's thread (In-Reply-To / References), then record it."""
    email = email.lower()
    with db.connect() as con:
        last_in = con.execute(
            "SELECT msgid, from_addr FROM messages WHERE contact_email=? AND direction='in' ORDER BY date DESC LIMIT 1",
            (email,),
        ).fetchone()
        refs = [r["msgid"] for r in con.execute(
            "SELECT msgid FROM messages WHERE contact_email=? AND msgid LIKE '<%' ORDER BY date", (email,)
        )]
    # Reply to whoever wrote last (a colleague may have answered for the contact).
    real_to = (last_in["from_addr"].split(",")[0] if last_in and last_in["from_addr"] else email)
    to = es.TEST_EMAIL if test else real_to
    msgid = make_msgid(domain=(es.GMAIL_ADDRESS or "local").split("@")[-1])

    msg = MIMEMultipart("alternative")
    msg["From"] = es.GMAIL_ADDRESS
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = msgid
    if last_in:
        msg["In-Reply-To"] = last_in["msgid"]
    if refs:
        msg["References"] = " ".join(refs[-10:])
    msg.attach(MIMEText(body, "plain", "utf-8"))
    msg.attach(MIMEText(_text_to_html(body), "html", "utf-8"))

    if live:
        smtp = _smtp()
        try:
            smtp.sendmail(es.GMAIL_ADDRESS, to, msg.as_string())
        finally:
            smtp.quit()
    if live and not test:
        with db.connect() as con:
            con.execute(
                """INSERT OR IGNORE INTO messages(msgid, thrid, contact_email, direction, date, from_addr, to_addrs, subject, body, has_body, analyzed)
                   VALUES(?, (SELECT thrid FROM messages WHERE contact_email=? AND thrid IS NOT NULL ORDER BY date DESC LIMIT 1),
                          ?, 'out', ?, ?, ?, ?, ?, 1, 1)""",
                (msgid, email, email, db.now(), es.GMAIL_ADDRESS.lower(), real_to, subject, body),
            )
            con.execute("UPDATE contacts SET needs_action=0 WHERE email=?", (email,))
            con.execute("DELETE FROM drafts WHERE contact_email=?", (email,))
            db.refresh_aggregates(con, [email])
    events.bump()
    return {"to": to, "mode": mode_label(live, test), "sent": live}


def eligible(sheet: str, mode: str, followup_days: int | None = None, start_row: int | None = None) -> list[dict]:
    """Contacts a campaign would email, in sheet order. send: Status null. followup: Status email_sent.
    start_row is the spreadsheet row number (header = row 1, first contact = row 2)."""
    want = "null" if mode == "send" else "email_sent"
    days = config.FOLLOWUP_AFTER_DAYS if followup_days is None else followup_days
    with db.connect() as con:
        rows = [dict(r) for r in con.execute(
            "SELECT email, name, company, last_sent_at, row_idx + 2 AS row FROM contacts WHERE sheet=? AND status=? AND row_idx + 2 >= ? ORDER BY row_idx",
            (sheet, want, start_row or 0),
        )]
        reserved = {
            r[0] for r in con.execute(
                """SELECT be.contact_email FROM batch_emails be JOIN batches b ON b.id = be.batch_id
                   WHERE be.status IN ('pending','written') AND b.status NOT IN ('done','cancelled')"""
            )
        }
    if reserved:
        rows = [r for r in rows if r["email"] not in reserved]
    if mode == "followup" and days > 0:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        # last_sent_at unknown (sent before the first Gmail sync window) counts as old enough
        rows = [r for r in rows if not r["last_sent_at"] or r["last_sent_at"] <= cutoff]
    return rows


def preview(mode: str, email: str | None, sheet: str | None = None, style: str = "original") -> tuple[str, str]:
    """Render the email for one contact: the given email, else the first one this campaign would send to.
    A style other than 'original' asks the AI for a fresh version (each preview differs)."""
    row = {"Name": "", "Company": ""}
    if not email and sheet:
        nxt = eligible(sheet, mode)
        email = nxt[0]["email"] if nxt else None
    if email:
        with db.connect() as con:
            r = con.execute("SELECT name, company FROM contacts WHERE email=?", (email.lower(),)).fetchone()
        if r:
            row = {"Name": r["name"], "Company": r["company"]}
    if style and style != "original":
        from . import writer

        subject, body = writer.compose(mode, style, row["Name"], row["Company"])
        return subject, es.render_email_html(body, name=es.format_name(row["Name"]), company=es.format_company(row["Company"]))
    template = es.MAIN_EMAIL_TEMPLATE if mode == "send" else es.FOLLOWUP_EMAIL_TEMPLATE
    subject = es.DEFAULT_SUBJECT if mode == "send" else es.FOLLOWUP_SUBJECT
    return subject, es.render_email_html(template, name=es.format_name(row["Name"]), company=es.format_company(row["Company"]))


def pick_variants(targets: list[dict], style_key: str, kind: str) -> list[str]:
    """Style per contact. Follow-ups keep the contact's first-email style. 'mix' balances across
    enabled styles, so every style gets a comparable number of contacts."""
    from . import writer

    enabled = [s["key"] for s in writer.styles()]
    with db.connect() as con:
        known = {r["email"]: r["variant"] for r in con.execute("SELECT email, variant FROM contacts WHERE variant IS NOT NULL")}
        counts = {k: 0 for k in enabled}
        for v in known.values():
            if v in counts:
                counts[v] += 1
    out = []
    for t in targets:
        if kind == "followup" and known.get(t["email"]):
            out.append(known[t["email"]])
        elif style_key != "mix":
            out.append(style_key)
        else:
            k = min(enabled, key=lambda s: counts[s])
            counts[k] += 1
            out.append(k)
    return out


def run_campaign(
    sheet: str, mode: str, limit: int, live: bool, test: bool, subject: str,
    followup_days: int | None, log: Log, should_stop: Callable[[], bool], style: str = "original",
    start_row: int | None = None, progress: Callable[..., None] = lambda **kw: None,
) -> dict:
    """Send one campaign. Every step is logged; progress(...) keeps a live counter for the UI."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from . import writer

    what = "first emails" if mode == "send" else "follow-ups"
    log(f"Looking up contacts in {sheet} ready for {what}" + (f", from sheet row {start_row}" if start_row else "") + " ...")
    targets = eligible(sheet, mode, followup_days, start_row)[: max(0, limit)]
    if not targets:
        log("Nothing to send: no contacts match.")
        progress(phase="done", total=0)
        return {"sent": 0}
    log(f"{len(targets)} contacts: sheet rows {targets[0]['row']}-{targets[-1]['row']}. Mode: {mode_label(live, test)}.")
    variants = pick_variants(targets, style, mode)
    mix = {}
    for v in variants:
        mix[v] = mix.get(v, 0) + 1
    log("Styles: " + ", ".join(f"{k} x{n}" for k, n in mix.items()))
    attachment = es.RESUME_ATTACHMENT_PATH if mode == "send" else None
    if attachment:
        log(f"Attaching {attachment.split(chr(92))[-1].split('/')[-1]} to every email.")
    new_status = "email_sent" if mode == "send" else "followup_sent"
    total = len(targets)
    written_n = [0]
    lock = threading.Lock()
    progress(phase="starting", total=total, done=0, sent=0, failed=0, written=0, current=None)

    def write(i: int):
        t, v = targets[i], variants[i]
        if should_stop():
            return None
        if v == writer.CONTROL:
            tpl = es.MAIN_EMAIL_TEMPLATE if mode == "send" else es.FOLLOWUP_EMAIL_TEMPLATE
            with lock:
                written_n[0] += 1
                progress(written=written_n[0])
            return subject, tpl, v
        t0 = time.time()
        for attempt in range(3):
            if attempt:
                time.sleep(4 * attempt)  # back off: usually an OpenAI rate limit or a dropped connection
            if should_stop():
                return None
            try:
                s, body = writer.compose(mode, v, t["name"], t["company"])
                with lock:
                    written_n[0] += 1
                    progress(written=written_n[0])
                log(f"  AI wrote row {t['row']} ({v}) in {time.time() - t0:.1f}s: \"{s}\"")
                return s, body, v
            except Exception as exc:  # noqa: BLE001
                log(f"  [WARN] AI writing failed for row {t['row']} (try {attempt + 1}/3): {str(exc)[:120]}")
        log(f"  [WARN] row {t['row']}: falling back to the original template")
        tpl = es.MAIN_EMAIL_TEMPLATE if mode == "send" else es.FOLLOWUP_EMAIL_TEMPLATE
        with lock:
            written_n[0] += 1
            progress(written=written_n[0])
        return subject, tpl, writer.CONTROL

    # the emailer's send_email reads these module settings and logs through es.log
    saved = (es.TEST_MODE, es.DRY_RUN, es.log)
    es.TEST_MODE, es.DRY_RUN = test, not live
    smtp = None
    sent = failed = in_batch = done = 0
    pool = ThreadPoolExecutor(max_workers=4)
    AHEAD = 6  # emails written ahead of the one being sent: enough to never wait, little waste on Stop
    futures: dict[int, object] = {}

    def written_in_order():
        for i in range(total):
            for j in range(i, min(total, i + AHEAD)):
                if j not in futures:
                    futures[j] = pool.submit(write, j)
            yield futures.pop(i).result()  # type: ignore[union-attr]

    limit_hit = [False]
    
    def on_es_log(level: str, message: str) -> None:
        if level in ("ERROR", "WARN"):
            log(f"  [{level}] {message}")
            low = message.lower()
            if "5.4.5" in low or "sending limit" in low or "daily user sending" in low or "quota" in low:
                limit_hit[0] = True

    es.log = on_es_log
    consecutive_fail = 0
    try:
        if live:
            progress(phase="connecting")
            log(f"Connecting to Gmail SMTP as {es.GMAIL_ADDRESS} ...")
            smtp = _smtp()
            log("Connected.")
        if any(v != writer.CONTROL for v in variants):
            log("Writing emails with AI (4 at a time, ahead of sending) ...")
            progress(phase="writing")
        for i, written in enumerate(written_in_order(), 1):
            t = targets[i - 1]
            if should_stop() or written is None:
                log("Stopped by you. Emails already sent stay sent; the rest are untouched.")
                progress(phase="stopped")
                break
            subj, body, variant = written
            to = es.TEST_EMAIL if test else t["email"]
            progress(phase="sending", current={"row": t["row"], "email": t["email"], "company": t["company"], "variant": variant})
            log(f"[{i}/{total}] row {t['row']} · {t['company'] or '-'} · {t['name'] or '-'} <{t['email']}> · {variant}")
            log(f"  Subject: {subj}")
            log(f"  {'Would send' if not live else 'Sending'} to {to}{' (test redirect)' if test and live else ''} ...")
            if smtp is not None:
                try:
                    smtp.noop()
                except Exception:  # noqa: BLE001 - Gmail closes idle connections (cooldowns, slow AI)
                    log("  Gmail connection dropped: reconnecting ...")
                    try:
                        smtp.close()
                    except Exception:  # noqa: BLE001
                        pass
                    smtp = _smtp()
                    log("  Reconnected.")
            t0 = time.time()
            ok = es.send_email(
                smtp=smtp, row={"Name": t["name"], "Company": t["company"], "Email": t["email"]},  # type: ignore[arg-type]
                subject=subj, template=body, attachment_path=attachment,
            )
            text = body.replace("{{", "{").replace("}}", "}")
            if variant == writer.CONTROL:
                try:
                    text = body.format(name=es.format_name(t["name"]), company=es.format_company(t["company"]), resume_link=es.RESUME_LINK)
                except (KeyError, IndexError, ValueError):
                    pass
            with db.connect() as con:
                con.execute(
                    "INSERT INTO sent_emails(contact_email, kind, variant, subject, body, sent_at, mode) VALUES(?,?,?,?,?,?,?)",
                    (t["email"], mode, variant, subj, text, db.now(), "live" if live and not test else ("test" if live else "dry")),
                )
            done += 1
            consecutive_fail = 0 if ok else consecutive_fail + 1
            if ok:
                sent += 1
                if not live:
                    log("  OK (dry run: nothing sent, sheet unchanged)")
                elif test:
                    log(f"  Sent in {time.time() - t0:.1f}s (test: sheet unchanged)")
                else:
                    log(f"  Sent in {time.time() - t0:.1f}s")
                    errs = sheets.set_status([t["email"]], new_status, source="csv")
                    with db.connect() as con:
                        con.execute(
                            "UPDATE contacts SET last_sent_at=?, sent_count=sent_count+1, first_sent_at=COALESCE(first_sent_at, ?) WHERE email=?",
                            (db.now(), db.now(), t["email"]),
                        )
                        if mode == "send":
                            con.execute("UPDATE contacts SET variant=?, variant_at=? WHERE email=?", (variant, db.now(), t["email"]))
                    log(f"  Sheet row {t['row']}: Status -> {new_status}" if not errs else f"  [WARN] {'; '.join(errs)}")
                events.bump()
            else:
                failed += 1
                log("  [ERROR] Not sent (see the error above); the row keeps its status and is retried next run")
            progress(done=done, sent=sent, failed=failed)
            if limit_hit[0]:
                log("[ERROR] Gmail's daily sending limit was hit: stopping. The remaining rows keep their status; run again tomorrow.")
                progress(phase="stopped")
                break
            if consecutive_fail >= 5:
                log("[ERROR] 5 sends in a row failed: stopping so nothing is wasted. Check the errors above.")
                progress(phase="stopped")
                break
            in_batch += 1
            if i < total and live:
                pause = random.uniform(es.MIN_DELAY_SECONDS, es.MAX_DELAY_SECONDS)
                if in_batch >= es.BATCH_SIZE:
                    pause += es.BATCH_COOLDOWN_SECONDS
                    log(f"  Batch of {es.BATCH_SIZE} done: cooling down {pause:.0f}s (BATCH_COOLDOWN_SECONDS) ...")
                    in_batch = 0
                else:
                    log(f"  Waiting {pause:.1f}s before the next email ...")
                progress(phase="waiting")
                time.sleep(pause)
        else:
            progress(phase="done")
        for f in futures.values():
            f.cancel()  # type: ignore[attr-defined]
    except Exception as exc:
        progress(phase="failed")
        log(f"[ERROR] {exc}")
        raise
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
        es.TEST_MODE, es.DRY_RUN, es.log = saved
        if smtp is not None:
            try:
                smtp.quit()
                log("Disconnected from Gmail.")
            except Exception:  # noqa: BLE001
                pass
    log(f"Finished: {sent} sent, {failed} failed, {total - done} not reached.")
    return {"sent": sent, "failed": failed}
