"""Local SQLite store: one row per contacted address, every related Gmail message, drafts."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS contacts (
    email TEXT PRIMARY KEY,
    name TEXT, company TEXT, sheet TEXT, row_idx INTEGER,
    status TEXT NOT NULL DEFAULT 'null',
    status_source TEXT NOT NULL DEFAULT 'csv',   -- csv | auto | manual
    csv_pending INTEGER NOT NULL DEFAULT 0,      -- status not yet written to the sheet (file was locked)
    notes TEXT NOT NULL DEFAULT '',
    first_sent_at TEXT, last_sent_at TEXT, sent_count INTEGER NOT NULL DEFAULT 0,
    last_reply_at TEXT, reply_count INTEGER NOT NULL DEFAULT 0,
    needs_action INTEGER NOT NULL DEFAULT 0,     -- an unhandled reply is waiting
    category TEXT, sentiment TEXT, score REAL, summary TEXT, next_action TEXT, analyzed_at TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS contacts_status ON contacts(status);
CREATE INDEX IF NOT EXISTS contacts_sheet ON contacts(sheet, row_idx);

CREATE TABLE IF NOT EXISTS messages (
    msgid TEXT PRIMARY KEY,
    uid INTEGER, thrid TEXT,
    contact_email TEXT NOT NULL,
    direction TEXT NOT NULL,                     -- out | in | bounce
    date TEXT, from_addr TEXT, to_addrs TEXT, subject TEXT,
    body TEXT, has_body INTEGER NOT NULL DEFAULT 0,
    analyzed INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS messages_contact ON messages(contact_email, date);
CREATE INDEX IF NOT EXISTS messages_thread ON messages(thrid);

CREATE TABLE IF NOT EXISTS drafts (
    contact_email TEXT PRIMARY KEY,
    subject TEXT, body TEXT, updated_at TEXT
);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

-- every email a tracker campaign actually sent, with the exact subject and text
CREATE TABLE IF NOT EXISTS sent_emails (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    contact_email TEXT NOT NULL, kind TEXT, variant TEXT,
    subject TEXT, body TEXT, sent_at TEXT, mode TEXT
);
CREATE INDEX IF NOT EXISTS sent_emails_contact ON sent_emails(contact_email);

-- scheduled batches: emails written ahead as drafts, sent later spread over a window with jitter
CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT, name TEXT,
    sheet TEXT, kind TEXT, style TEXT, subject TEXT,
    mode TEXT,                                  -- live | test | dry
    status TEXT,                                -- preparing | ready | scheduled | sending | paused | done | cancelled
    scheduled_at TEXT, window_min REAL,         -- UTC start, and minutes the sends are spread over
    note TEXT                                   -- why it paused, etc.
);
CREATE TABLE IF NOT EXISTS batch_emails (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL,
    contact_email TEXT NOT NULL, row INTEGER, name TEXT, company TEXT,
    variant TEXT, subject TEXT, body TEXT,      -- final markdown, braces not escaped
    status TEXT,                                -- pending | written | sent | failed | skipped | cancelled
    send_at TEXT, sent_at TEXT, error TEXT
);
CREATE INDEX IF NOT EXISTS batch_emails_batch ON batch_emails(batch_id, status, send_at);
CREATE INDEX IF NOT EXISTS batch_emails_contact ON batch_emails(contact_email, status);
CREATE TABLE IF NOT EXISTS batch_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id INTEGER, ts TEXT, line TEXT
);
CREATE INDEX IF NOT EXISTS batch_log_batch ON batch_log(batch_id, id);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(config.DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=30000")
    return con


# columns added after the first version: (table, column, type)
MIGRATIONS = [
    ("messages", "bounce_kind", "TEXT"),        # not_found | blocked | unreachable | mailbox_full | other
    ("messages", "bounce_final", "INTEGER"),    # 0 = only a 'Gmail will retry' delay notice
    ("messages", "bounce_detail", "TEXT"),      # the server's answer, e.g. "550 5.1.1 ... does not exist"
    ("contacts", "delivery", "TEXT"),           # see delivery.STATE_LABELS
    ("contacts", "delivery_detail", "TEXT"),
    ("contacts", "new_contacts", "TEXT"),       # JSON list of addresses a reply pointed to
    ("contacts", "variant", "TEXT"),            # email style this contact got (emailer/styles.json)
    ("contacts", "variant_at", "TEXT"),         # when that styled first email went out
]


def init() -> None:
    with connect() as con:
        con.executescript(SCHEMA)
        for table, column, ctype in MIGRATIONS:
            have = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
            if column not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ctype}")


def get_meta(con: sqlite3.Connection, key: str, default: str = "") -> str:
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(con: sqlite3.Connection, key: str, value: str) -> None:
    con.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def refresh_aggregates(con: sqlite3.Connection, emails: list[str] | None = None) -> None:
    """Recompute sent/reply counts and dates on contacts from the messages table."""
    where, args = "", []
    if emails is not None:
        if not emails:
            return
        where = f"WHERE email IN ({','.join('?' * len(emails))})"
        args = list(emails)
    con.execute(
        f"""
        UPDATE contacts SET
          sent_count = (SELECT COUNT(*) FROM messages m WHERE m.contact_email = contacts.email AND m.direction='out'),
          first_sent_at = (SELECT MIN(date) FROM messages m WHERE m.contact_email = contacts.email AND m.direction='out'),
          last_sent_at = (SELECT MAX(date) FROM messages m WHERE m.contact_email = contacts.email AND m.direction='out'),
          reply_count = (SELECT COUNT(*) FROM messages m WHERE m.contact_email = contacts.email AND m.direction='in'),
          last_reply_at = (SELECT MAX(date) FROM messages m WHERE m.contact_email = contacts.email AND m.direction='in')
        {where}
        """,
        args,
    )
