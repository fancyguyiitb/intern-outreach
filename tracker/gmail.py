"""Read-only Gmail sync over IMAP, using the same app password as the emailer.

Pulls headers of every message in All Mail since the last sync, keeps only those to or from a
contact (or in a thread with one, so a colleague's reply counts too, plus bounces), then fetches
the full text of replies. Nothing is ever changed in the mailbox: the folder is opened read-only
and bodies are fetched with BODY.PEEK, so read/unread state stays as it is.
"""
from __future__ import annotations

import email
import email.policy
import html as htmllib
import imaplib
import re
from datetime import datetime, timedelta, timezone
from email.utils import getaddresses, parsedate_to_datetime
from typing import Callable

from . import config, db, delivery, events, sheets

HEADER_FIELDS = "FROM TO CC DATE SUBJECT MESSAGE-ID X-FAILED-RECIPIENTS"
BOUNCE_SENDERS = ("mailer-daemon@", "postmaster@")
CHUNK = 400

Log = Callable[[str], None]


def connect() -> imaplib.IMAP4_SSL:
    if not config.GMAIL_ADDRESS or not config.GMAIL_APP_PASSWORD:
        raise RuntimeError("GMAIL_ADDRESS / GMAIL_APP_PASSWORD missing in .env")
    imap = imaplib.IMAP4_SSL(config.IMAP_HOST)
    imap.login(config.GMAIL_ADDRESS, config.GMAIL_APP_PASSWORD)
    return imap


def _all_mail_folder(imap: imaplib.IMAP4_SSL) -> str:
    """The \\All folder's name depends on the account language ([Gmail]/All Mail, [Google Mail]/Alle Nachrichten ...)."""
    typ, data = imap.list()
    for raw in data or []:
        line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        if "\\All" in line:
            m = re.search(r'"([^"]+)"\s*$', line) or re.search(r"(\S+)\s*$", line)
            if m:
                return m.group(1)
    return "[Gmail]/All Mail"


def _addrs(value: str | None) -> list[str]:
    return [a.lower() for _, a in getaddresses([value or ""]) if "@" in a]


def _iso(date_header: str | None) -> str | None:
    if not date_header:
        return None
    try:
        d = parsedate_to_datetime(date_header)
    except (TypeError, ValueError):
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc).isoformat(timespec="seconds")


def _fetch_headers(imap: imaplib.IMAP4_SSL, uids: list[bytes]) -> list[dict]:
    out = []
    for i in range(0, len(uids), CHUNK):
        chunk = b",".join(uids[i : i + CHUNK])
        typ, data = imap.uid("FETCH", chunk, f"(X-GM-THRID BODY.PEEK[HEADER.FIELDS ({HEADER_FIELDS})])")
        if typ != "OK":
            continue
        for item in data:
            if not isinstance(item, tuple):
                continue
            meta = item[0].decode("ascii", "replace")
            uid = re.search(r"UID (\d+)", meta)
            thrid = re.search(r"X-GM-THRID (\d+)", meta)
            msg = email.message_from_bytes(item[1], policy=email.policy.default)
            out.append(
                {
                    "uid": int(uid.group(1)) if uid else None,
                    "thrid": thrid.group(1) if thrid else None,
                    "from": _addrs(str(msg.get("From", ""))),
                    "to": _addrs(str(msg.get("To", ""))) + _addrs(str(msg.get("Cc", ""))),
                    "failed": _addrs(str(msg.get("X-Failed-Recipients", ""))),
                    "subject": str(msg.get("Subject", "")),
                    "date": _iso(str(msg.get("Date", ""))),
                    "msgid": str(msg.get("Message-ID", "")).strip(),
                }
            )
    return out


QUOTE_MARKERS = re.compile(
    r"^(On .{0,200}wrote:|-----Original Message-----|From: .+|________________________________|Sent from my )",
    re.IGNORECASE,
)


def _html_to_text(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style).*?</\1>", "", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>", "\n", raw)
    raw = re.sub(r"<[^>]+>", "", raw)
    return htmllib.unescape(raw)


def _strip_quoted(text: str) -> str:
    """Keep the new part of a reply: cut at the first 'On ... wrote:' / quoted block."""
    lines = []
    for line in text.replace("\r\n", "\n").split("\n"):
        if QUOTE_MARKERS.match(line.strip()) and lines:
            break
        if line.lstrip().startswith(">"):
            continue
        lines.append(line.rstrip())
    out = "\n".join(lines).strip()
    return re.sub(r"\n{3,}", "\n\n", out)


def message_text(raw: bytes) -> str:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return ""
    try:
        content = part.get_content()
    except (LookupError, UnicodeDecodeError):
        content = part.get_payload(decode=True).decode("utf-8", "replace")
    if part.get_content_type() == "text/html":
        content = _html_to_text(content)
    return _strip_quoted(content)[:8000]


def _fetch_bodies(imap: imaplib.IMAP4_SSL, con, log: Log) -> int:
    rows = con.execute(
        """SELECT msgid, uid FROM messages WHERE has_body=0 AND uid IS NOT NULL AND (
             direction IN ('in','bounce')
             OR thrid IN (SELECT thrid FROM messages WHERE direction='in'))"""
    ).fetchall()
    by_uid = {r["uid"]: r["msgid"] for r in rows}
    uids = sorted(by_uid)
    for i in range(0, len(uids), 50):
        chunk = ",".join(str(u) for u in uids[i : i + 50]).encode()
        typ, data = imap.uid("FETCH", chunk, "(BODY.PEEK[])")
        if typ != "OK":
            continue
        for item in data or []:
            if not isinstance(item, tuple):
                continue
            m = re.search(rb"UID (\d+)", item[0])
            msgid = by_uid.get(int(m.group(1))) if m else None
            if msgid:
                con.execute("UPDATE messages SET body=?, has_body=1 WHERE msgid=?", (message_text(item[1]), msgid))
        con.commit()
        log(f"  read {min(i + 50, len(uids))}/{len(uids)} message bodies")
    return len(rows)


def sync(log: Log = print) -> dict:
    """Pull new mail. Returns counts of what was found."""
    me = config.GMAIL_ADDRESS.lower()
    with db.connect() as con:
        contacts = {r["email"] for r in con.execute("SELECT email FROM contacts")}
        known_threads = {
            r["thrid"]: r["contact_email"]
            for r in con.execute("SELECT thrid, contact_email FROM messages WHERE direction='out' AND thrid IS NOT NULL")
        }
        last_uid = int(db.get_meta(con, "gmail_last_uid", "0") or 0)
        last_validity = db.get_meta(con, "gmail_uidvalidity")

    log("Connecting to Gmail ...")
    imap = connect()
    try:
        folder = _all_mail_folder(imap)
        typ, _ = imap.select(f'"{folder}"', readonly=True)
        if typ != "OK":
            raise RuntimeError(f"cannot open {folder}")
        validity = (imap.untagged_responses.get("UIDVALIDITY") or [b""])[0]
        validity = validity.decode() if isinstance(validity, bytes) else str(validity)
        if validity != last_validity:
            last_uid = 0  # mailbox renumbered (or first run): read the whole window again
        if last_uid:
            typ, data = imap.uid("SEARCH", None, f"UID {last_uid + 1}:*")
        else:
            since = (datetime.now() - timedelta(days=config.SYNC_DAYS)).strftime("%d-%b-%Y")
            log(f"First sync: reading mail since {since} (TRACKER_SYNC_DAYS={config.SYNC_DAYS})")
            typ, data = imap.uid("SEARCH", None, f"SINCE {since}")
        uids = [u for u in (data[0].split() if data and data[0] else []) if int(u) > last_uid]
        log(f"{len(uids)} new messages in {folder}; reading headers ...")
        headers = _fetch_headers(imap, uids)

        # outgoing first, so a reply's thread is known even when both arrive in one sync
        found = {"out": 0, "in": 0, "bounce": 0}
        rows = []
        for h in sorted(headers, key=lambda h: h["uid"] or 0):
            if not h["msgid"]:
                h["msgid"] = f"<uid-{h['uid']}@gmail-sync>"
            sender = h["from"][0] if h["from"] else ""
            if sender == me:
                hit = next((a for a in h["to"] if a in contacts), None)
                if hit:
                    rows.append((h, hit, "out"))
                    if h["thrid"]:
                        known_threads[h["thrid"]] = hit
                continue
            if sender.startswith(BOUNCE_SENDERS):
                hit = next((a for a in h["failed"] if a in contacts), None) or known_threads.get(h["thrid"] or "")
                if hit:
                    rows.append((h, hit, "bounce"))
                continue
            hit = sender if sender in contacts else known_threads.get(h["thrid"] or "")
            if hit:
                rows.append((h, hit, "in"))

        touched: set[str] = set()
        new_in: set[str] = set()
        with db.connect() as con:
            for h, contact, direction in rows:
                cur = con.execute(
                    """INSERT OR IGNORE INTO messages(msgid, uid, thrid, contact_email, direction, date, from_addr, to_addrs, subject)
                       VALUES(?,?,?,?,?,?,?,?,?)""",
                    (h["msgid"], h["uid"], h["thrid"], contact, direction, h["date"],
                     ",".join(h["from"]), ",".join(h["to"]), h["subject"]),
                )
                if cur.rowcount:
                    found[direction] += 1
                    touched.add(contact)
                    if direction == "in":
                        new_in.add(contact)
            log(f"Matched {found['out']} sent, {found['in']} replies, {found['bounce']} bounces")
            n = _fetch_bodies(imap, con, log)
            if n:
                log(f"Read {n} message bodies")
            db.refresh_aggregates(con, sorted(touched))
            n = delivery.classify_new(con)
            if n:
                log(f"Classified {n} bounce notices")
            to_bounce = delivery.refresh(con)
            if new_in:
                con.executemany("UPDATE contacts SET needs_action=1 WHERE email=?", [(e,) for e in new_in])
            max_uid = max([int(u) for u in uids], default=last_uid)
            db.set_meta(con, "gmail_last_uid", str(max_uid))
            db.set_meta(con, "gmail_uidvalidity", validity)
            db.set_meta(con, "synced_at", db.now())
    finally:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass
    events.bump()
    if to_bounce:
        # every final bounce (address gone, company firewall / filter block, ...) is a dead address
        errors = sheets.set_status(to_bounce, "bounced", source="auto")
        log(f"Marked {len(to_bounce)} bounced / blocked addresses as 'bounced' in the sheets")
        for e in errors:
            log(f"WARN: {e}")
    return {**found, "newly_bounced": len(to_bounce), "contacts_with_new_replies": len(new_in)}
