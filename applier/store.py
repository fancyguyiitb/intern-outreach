"""Persistent memory: learned answers and the application log. Lives in data/radar.db next to the crawl data."""
from __future__ import annotations

import difflib
import json
import re
import sqlite3
from datetime import datetime, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS answers (
    id INTEGER PRIMARY KEY,
    key TEXT UNIQUE,          -- normalized question, or canon:<name> for well-known questions
    question TEXT,
    answer TEXT,
    source TEXT,              -- setup | user | edit | llm | profile
    uses INTEGER DEFAULT 0,
    created_at TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS applications (
    apply_link TEXT PRIMARY KEY,
    company TEXT,
    role TEXT,
    status TEXT,              -- applied | skipped | closed | failed | needs_input
    detail TEXT,
    answers_json TEXT,
    attempted_at TEXT,
    submitted_at TEXT
);
"""


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize(q: str) -> str:
    q = (q or "").lower()
    q = re.sub(r"\(required\)|\(optional\)|[*✱]", " ", q)
    q = re.sub(r"[^a-z0-9 ]+", " ", q)
    q = re.sub(r"^(please )?(enter|provide|select|choose|state|tell us)( your)? ", "", q.strip())
    return re.sub(r"\s+", " ", q).strip()[:300]


class Store:
    def __init__(self):
        config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(config.DB_PATH, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(applications)")}
        if "record_path" not in cols:  # file with everything that was submitted (answers, letter, contact)
            self.conn.execute("ALTER TABLE applications ADD COLUMN record_path TEXT")
            self.conn.commit()

    # ---------------- answers
    def remember(self, question: str, answer: str, source: str, key: str | None = None):
        key = key or normalize(question)
        if not key or answer is None:
            return
        row = self.conn.execute("SELECT source FROM answers WHERE key=?", (key,)).fetchone()
        # never let a machine guess overwrite something the user said
        if row and row["source"] in ("user", "setup", "edit") and source == "llm":
            return
        self.conn.execute(
            """INSERT INTO answers (key, question, answer, source, created_at, updated_at) VALUES (?,?,?,?,?,?)
               ON CONFLICT(key) DO UPDATE SET answer=excluded.answer, source=excluded.source,
               question=excluded.question, updated_at=excluded.updated_at""",
            (key, question, str(answer), source, now(), now()),
        )
        self.conn.commit()

    def recall(self, question: str, key: str | None = None) -> sqlite3.Row | None:
        key = key or normalize(question)
        row = self.conn.execute("SELECT * FROM answers WHERE key=?", (key,)).fetchone()
        if row is None and not key.startswith("canon:"):
            keys = [r["key"] for r in self.conn.execute("SELECT key FROM answers WHERE key NOT LIKE 'canon:%'")]
            close = difflib.get_close_matches(key, keys, n=1, cutoff=0.92)
            if close:
                row = self.conn.execute("SELECT * FROM answers WHERE key=?", (close[0],)).fetchone()
        if row is not None:
            self.conn.execute("UPDATE answers SET uses=uses+1 WHERE id=?", (row["id"],))
            self.conn.commit()
        return row

    def all_answers(self, limit: int = 120) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM answers ORDER BY (source IN ('user','setup','edit')) DESC, uses DESC, updated_at DESC LIMIT ?", (limit,)
        ).fetchall()

    def forget(self, ident: str) -> int:
        cur = self.conn.execute("DELETE FROM answers WHERE id=? OR key=?", (ident, ident))
        self.conn.commit()
        return cur.rowcount

    # ---------------- applications
    def answers_changed_at(self) -> str:
        """When any learned answer last changed: deferred applications retry after this moves."""
        return self.conn.execute("SELECT COALESCE(MAX(updated_at), '') FROM answers").fetchone()[0]

    def submitted_today(self) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM applications WHERE status IN ('applied','unconfirmed') AND substr(attempted_at,1,10)=?",
            (now()[:10],),
        ).fetchone()[0]

    def application(self, link: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM applications WHERE apply_link=?", (link,)).fetchone()

    def log_application(self, link: str, company: str, role: str, status: str, detail: str = "", answers: dict | None = None,
                        record: str | None = None):
        submitted = now() if status == "applied" else None
        self.conn.execute(
            """INSERT INTO applications (apply_link, company, role, status, detail, answers_json, attempted_at, submitted_at, record_path)
               VALUES (?,?,?,?,?,?,?,?,?)
               ON CONFLICT(apply_link) DO UPDATE SET status=excluded.status, detail=excluded.detail,
               answers_json=COALESCE(excluded.answers_json, answers_json), attempted_at=excluded.attempted_at,
               submitted_at=COALESCE(excluded.submitted_at, submitted_at), record_path=COALESCE(excluded.record_path, record_path)""",
            (link, company, role, status, detail[:500], json.dumps(answers, ensure_ascii=False) if answers else None, now(), submitted, record),
        )
        self.conn.commit()
