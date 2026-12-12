"""SQLite (WAL) via aiosqlite: one connection, one writer at a time, short transactions.

Every fact that came from the web stores source_url + fetched_at (provenance is mandatory)."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  domain TEXT UNIQUE,                       -- registrable domain, lowercase; NULL until resolved
  website TEXT,
  is_indian INTEGER, india_evidence TEXT,   -- JSON list
  company_type TEXT CHECK(company_type IN ('startup','scaleup','established','unknown')),
  size_hint TEXT, funding_stage TEXT, last_funding_date TEXT,
  remote_friendly INTEGER, takes_interns INTEGER,
  ats_type TEXT, ats_slug TEXT, careers_url TEXT,
  stack_tags TEXT,                          -- JSON list
  company_score REAL,
  status TEXT NOT NULL DEFAULT 'new',       -- new|resolved|classified|rejected|seed
  reject_reason TEXT,
  sources TEXT NOT NULL DEFAULT '[]',       -- JSON list of {source, url, seen_at}
  extra TEXT NOT NULL DEFAULT '{}',         -- JSON: people_hints, funding notes, india_only_source
  openings_checked_at TEXT, classified_at TEXT, people_checked_at TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS companies_status ON companies(status);
CREATE INDEX IF NOT EXISTS companies_name ON companies(name);

CREATE TABLE IF NOT EXISTS openings (
  id INTEGER PRIMARY KEY,
  company_id INTEGER NOT NULL REFERENCES companies(id),
  title TEXT NOT NULL, location TEXT, is_remote INTEGER, is_internship INTEGER,
  url TEXT UNIQUE, posted_at TEXT, description_text TEXT,
  source TEXT,                              -- ats:greenhouse|ats:lever|...|internshala|naukri|hn|html
  skills TEXT, stipend TEXT,                -- skills = JSON list
  role_match REAL, match_reasons TEXT,
  first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS openings_company ON openings(company_id);

CREATE TABLE IF NOT EXISTS people (
  id INTEGER PRIMARY KEY,
  company_id INTEGER NOT NULL REFERENCES companies(id),
  full_name TEXT NOT NULL, first_name TEXT, last_name TEXT,
  title TEXT, role_bucket TEXT,
  source_url TEXT NOT NULL, evidence TEXT, confidence REAL,
  published_email TEXT,                     -- only if the person/company published it on a fetched page
  fetched_at TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  UNIQUE(company_id, full_name)
);

CREATE TABLE IF NOT EXISTS email_patterns (
  domain TEXT PRIMARY KEY,
  pattern TEXT, confidence REAL,
  evidence TEXT NOT NULL DEFAULT '[]',      -- JSON list of {email, name, source_url}
  mx_host TEXT, mx_provider TEXT, mx_checked_at TEXT,
  is_catch_all INTEGER, catchall_checked_at TEXT,
  verifier_reliable INTEGER NOT NULL DEFAULT 1,
  bounce_count INTEGER NOT NULL DEFAULT 0,
  last_checked TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS known_emails (
  email TEXT PRIMARY KEY,
  domain TEXT NOT NULL,
  full_name TEXT,
  kind TEXT,                                -- personal|generic
  source TEXT NOT NULL,                     -- seed_db|site|hn|security_txt
  source_url TEXT, fetched_at TEXT
);
CREATE INDEX IF NOT EXISTS known_emails_domain ON known_emails(domain);

CREATE TABLE IF NOT EXISTS contacts (
  id INTEGER PRIMARY KEY,
  person_id INTEGER REFERENCES people(id),
  company_id INTEGER NOT NULL REFERENCES companies(id),
  email TEXT UNIQUE NOT NULL,
  contact_type TEXT NOT NULL,               -- person|published_generic
  origin TEXT NOT NULL,                     -- published|pattern_guess|seed_db|hunter
  origin_url TEXT,
  pattern TEXT, email_confidence REAL,
  state TEXT NOT NULL CHECK(state IN ('candidate','ready','parked','invalid','exported','suppressed')),
  verify_result TEXT,                       -- valid|invalid|catch_all|unknown|blocked
  verify_detail TEXT, verified_at TEXT,
  priority REAL, exported_at TEXT, export_blocked TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS contacts_state ON contacts(state);
CREATE INDEX IF NOT EXISTS contacts_company ON contacts(company_id);

CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY,
  stage TEXT NOT NULL, entity_type TEXT NOT NULL, entity_id INTEGER NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('queued','running','done','failed','dead')),
  priority INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
  run_after TEXT NOT NULL, locked_by TEXT, locked_at TEXT, last_error TEXT,
  finished_at TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  UNIQUE(stage, entity_type, entity_id)
);
CREATE INDEX IF NOT EXISTS jobs_claim ON jobs(stage, status, run_after, priority);

CREATE TABLE IF NOT EXISTS llm_cache (
  key TEXT PRIMARY KEY, model TEXT, response_json TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS ledger (
  id INTEGER PRIMARY KEY, service TEXT NOT NULL, units REAL NOT NULL, cost_usd REAL NOT NULL,
  stage TEXT, detail TEXT, ts TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ledger_service_ts ON ledger(service, ts);

CREATE TABLE IF NOT EXISTS fetch_log (
  id INTEGER PRIMARY KEY, url TEXT NOT NULL, host TEXT, status INTEGER, bytes INTEGER,
  kind TEXT, ts TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS fetch_log_host ON fetch_log(host, ts);

CREATE TABLE IF NOT EXISTS http_cache (
  url TEXT PRIMARY KEY, etag TEXT, last_modified TEXT, status INTEGER, content_type TEXT,
  body BLOB, fetched_at TEXT
);

CREATE TABLE IF NOT EXISTS smtp_log (
  id INTEGER PRIMARY KEY, domain TEXT, mx_host TEXT, provider TEXT, address TEXT,
  code INTEGER, result TEXT, detail TEXT, ts TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS smtp_log_ts ON smtp_log(ts);

CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, email TEXT NOT NULL, kind TEXT NOT NULL, ts TEXT NOT NULL, raw TEXT,
  UNIQUE(email, kind, ts)
);
CREATE TABLE IF NOT EXISTS suppression (
  email_or_domain TEXT PRIMARY KEY, reason TEXT, ts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS agents (
  name TEXT PRIMARY KEY, pid INTEGER, kind TEXT, status TEXT, started_at TEXT, heartbeat TEXT,
  done INTEGER NOT NULL DEFAULT 0, errors INTEGER NOT NULL DEFAULT 0, last_error TEXT, restarts INTEGER NOT NULL DEFAULT 0,
  note TEXT
);
CREATE TABLE IF NOT EXISTS host_slots (host TEXT PRIMARY KEY, next_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS delivered (
  email TEXT PRIMARY KEY, domain TEXT NOT NULL, full_name TEXT, sent_at TEXT, state TEXT NOT NULL, checked_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS delivered_domain ON delivered(domain);
CREATE TABLE IF NOT EXISTS source_items (
  url TEXT PRIMARY KEY, source TEXT NOT NULL, processed_at TEXT NOT NULL, note TEXT
);
"""

# columns added after the first version: (table, column, type)
MIGRATIONS: list[tuple[str, str, str]] = [
    ("contacts", "evidence_level", "TEXT"),        # L1 published | L2 delivered | L3 pattern-proven | L4 verified | L5 likely | L6 guess
    ("contacts", "evidence_detail", "TEXT"),
    ("contacts", "canary", "INTEGER"),             # 1 = send first for its domain; 0 = wait for the canary
    ("companies", "email_domain", "TEXT"),         # where employees' addresses live, when it differs from the website (go-mmt.com)
    ("people", "sheet_email", "TEXT"),             # work address listed for this person in my sheet (name-matched)
    ("people", "origin", "TEXT"),                  # sheet | site | search | source_hint | hn
    ("email_patterns", "examples", "INTEGER"),     # named examples explaining the pattern (delivered ones may count double)
    ("email_patterns", "delivered", "INTEGER"),    # tracker-delivered addresses that follow the pattern
    ("email_patterns", "bad_pattern", "TEXT"),     # a pattern that bounced here: never proven again
    ("email_patterns", "confirmed", "INTEGER"),    # 1 once a pattern address was delivered (canary passed)
]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    return utcnow().isoformat(timespec="seconds")


def iso_in(**delta: float) -> str:
    return (utcnow() + timedelta(**delta)).isoformat(timespec="seconds")


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def loads(text: str | None, default: Any) -> Any:
    if not text:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


class Database:
    """One aiosqlite connection guarded by an asyncio lock for writes."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self._con: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

    async def open(self) -> "Database":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._con = await aiosqlite.connect(str(self.path), timeout=30, isolation_level=None)
        self._con.row_factory = aiosqlite.Row
        await self._con.execute("PRAGMA journal_mode=WAL")
        await self._con.execute("PRAGMA busy_timeout=30000")
        await self._con.execute("PRAGMA foreign_keys=ON")
        await self._con.execute("PRAGMA synchronous=NORMAL")
        await self._con.executescript(SCHEMA)
        for table, column, ctype in MIGRATIONS:
            cur = await self._con.execute(f"PRAGMA table_info({table})")
            have = {r["name"] for r in await cur.fetchall()}
            if column not in have:
                await self._con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ctype}")
        return self

    async def close(self) -> None:
        if self._con is not None:
            await self._con.close()
            self._con = None

    @property
    def con(self) -> aiosqlite.Connection:
        assert self._con is not None, "Database not opened"
        return self._con

    # Every statement runs as ONE call on aiosqlite's worker thread (execute + fetch + close together).
    # Several async workers share this connection; if a SELECT were left half-read while another worker
    # wrote on the same connection, SQLite would have to upgrade that read snapshot to a write after a
    # different process committed, which fails at once with "database is locked" (no busy wait). Doing
    # the whole statement in one call means no read transaction is ever left open between awaits.
    async def _run(self, fn, *args):
        delay = 0.05
        for attempt in range(8):
            try:
                return await self.con._execute(fn, *args)  # one hop to the connection's thread
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc) and "busy" not in str(exc) or attempt == 7:
                    raise
                await asyncio.sleep(delay)
                delay = min(delay * 2, 2.0)

    def _sync_fetch(self, sql: str, params: tuple, one: bool):
        conn = self.con._conn
        cur = conn.execute(sql, params)
        try:
            return cur.fetchone() if one else cur.fetchall()
        finally:
            cur.close()

    def _sync_write(self, sql: str, params: tuple, returning: bool):
        conn = self.con._conn
        cur = conn.execute(sql, params)
        try:
            if returning:
                rows = cur.fetchall()   # consume the statement completely
                return rows[0] if rows else None
            if sql.lstrip()[:6].upper() == "INSERT":
                return cur.lastrowid
            return cur.rowcount
        finally:
            cur.close()

    # -- reads ---------------------------------------------------------------------------------
    async def fetchone(self, sql: str, params: Iterable[Any] = ()) -> aiosqlite.Row | None:
        return await self._run(self._sync_fetch, sql, tuple(params), True)

    async def fetchall(self, sql: str, params: Iterable[Any] = ()) -> list[aiosqlite.Row]:
        return list(await self._run(self._sync_fetch, sql, tuple(params), False))

    async def scalar(self, sql: str, params: Iterable[Any] = (), default: Any = None) -> Any:
        row = await self.fetchone(sql, params)
        if row is None:
            return default
        return row[0]

    # -- writes --------------------------------------------------------------------------------
    async def execute(self, sql: str, params: Iterable[Any] = ()) -> int:
        """Run one write; returns lastrowid for INSERTs, rowcount for everything else."""
        async with self._write_lock:
            return await self._run(self._sync_write, sql, tuple(params), False)

    async def execute_returning(self, sql: str, params: Iterable[Any] = ()) -> aiosqlite.Row | None:
        async with self._write_lock:
            return await self._run(self._sync_write, sql, tuple(params), True)

    async def executemany(self, sql: str, rows: Iterable[Iterable[Any]]) -> None:
        async with self._write_lock:
            data = [tuple(r) for r in rows]
            await self._run(lambda: self.con._conn.executemany(sql, data).close())

    class _Tx:
        def __init__(self, db: "Database"):
            self.db = db

        async def __aenter__(self):
            await self.db._write_lock.acquire()
            await self.db.con.execute("BEGIN IMMEDIATE")
            return self.db.con

        async def __aexit__(self, exc_type, exc, tb):
            try:
                if exc_type is None:
                    await self.db.con.execute("COMMIT")
                else:
                    await self.db.con.execute("ROLLBACK")
            finally:
                self.db._write_lock.release()

    def transaction(self) -> "Database._Tx":
        """`async with db.transaction() as con:` for several writes that must land together."""
        return Database._Tx(self)

    # -- meta ----------------------------------------------------------------------------------
    async def get_meta(self, key: str, default: str | None = None) -> str | None:
        v = await self.scalar("SELECT value FROM meta WHERE key=?", (key,))
        return default if v is None else v

    async def set_meta(self, key: str, value: str) -> None:
        await self.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )


def connect_readonly(path: Path | str) -> sqlite3.Connection | None:
    """Synchronous read-only handle to another tool's SQLite file (the tracker's outreach.db)."""
    p = Path(path)
    if not p.exists():
        return None
    uri = f"file:{p.resolve().as_posix()}?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    return con
