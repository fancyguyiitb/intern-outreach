"""SQLite storage. One file, a handful of tables, idempotent upserts."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    domain TEXT UNIQUE,
    website TEXT,
    region TEXT,
    location TEXT,
    description TEXT,
    source TEXT,
    funding_round TEXT,
    funding_amount_usd INTEGER,
    funding_date TEXT,
    team_size INTEGER,
    batch TEXT,
    article_url TEXT,
    github_org TEXT,
    ats TEXT,
    has_internship INTEGER DEFAULT 0,
    domain_resolved INTEGER DEFAULT 0,
    careers_url TEXT,
    first_seen TEXT,
    last_seen TEXT,
    enriched_at TEXT,
    status TEXT DEFAULT 'new'
);
CREATE INDEX IF NOT EXISTS idx_companies_name ON companies(name);

CREATE TABLE IF NOT EXISTS company_sources (
    company_id INTEGER REFERENCES companies(id) ON DELETE CASCADE,
    source TEXT,
    ref TEXT,
    seen_at TEXT,
    UNIQUE(company_id, source, ref)
);

CREATE TABLE IF NOT EXISTS people (
    id INTEGER PRIMARY KEY,
    company_id INTEGER REFERENCES companies(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    first_name TEXT,
    last_name TEXT,
    title TEXT,
    linkedin TEXT,
    github TEXT,
    twitter TEXT,
    source TEXT,
    source_url TEXT,
    first_seen TEXT,
    UNIQUE(company_id, name)
);

CREATE TABLE IF NOT EXISTS emails (
    id INTEGER PRIMARY KEY,
    company_id INTEGER REFERENCES companies(id) ON DELETE CASCADE,
    person_id INTEGER REFERENCES people(id) ON DELETE SET NULL,
    email TEXT UNIQUE,
    kind TEXT,          -- personal | generic
    confidence TEXT,    -- found | pattern | guess
    source TEXT,
    mx_ok INTEGER,
    first_seen TEXT
);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    company_id INTEGER REFERENCES companies(id) ON DELETE CASCADE,
    title TEXT,
    url TEXT UNIQUE,
    location TEXT,
    is_intern INTEGER DEFAULT 0,
    posted_at TEXT,
    first_seen TEXT
);

CREATE TABLE IF NOT EXISTS frontier (
    id INTEGER PRIMARY KEY,
    url TEXT UNIQUE,
    kind TEXT,              -- portfolio | fund_home
    found_from TEXT,
    added_at TEXT,
    last_crawled TEXT,
    companies_found INTEGER DEFAULT 0,
    status TEXT
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    started_at TEXT,
    finished_at TEXT,
    stats TEXT
);
"""


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class DB:
    def __init__(self, path: Path | None = None):
        self.path = Path(path or settings.db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(companies)")}
        if "domain_resolved" not in cols:
            self.conn.execute("ALTER TABLE companies ADD COLUMN domain_resolved INTEGER DEFAULT 0")
        if "careers_url" not in cols:
            self.conn.execute("ALTER TABLE companies ADD COLUMN careers_url TEXT")
        # drop rows left behind by companies deleted without FK enforcement
        for t in ("people", "emails", "jobs", "company_sources"):
            self.conn.execute(f"DELETE FROM {t} WHERE company_id NOT IN (SELECT id FROM companies)")
        self.conn.commit()

    # ---------- companies ----------
    def upsert_company(self, c: dict) -> int:
        """Insert or merge a company. Dedup key is domain, falling back to lower(name)."""
        ts = now()
        row = None
        if c.get("domain"):
            row = self.conn.execute("SELECT * FROM companies WHERE domain=?", (c["domain"],)).fetchone()
        if row is None:
            row = self.conn.execute(
                "SELECT * FROM companies WHERE lower(name)=lower(?) AND (domain IS NULL OR ?='' OR domain=?)",
                (c["name"], c.get("domain") or "", c.get("domain") or ""),
            ).fetchone()
        if row is None and c.get("domain"):
            label = c["domain"].split(".")[0]
            for cand in self.conn.execute("SELECT * FROM companies WHERE lower(name)=lower(?)", (c["name"],)):
                if cand["domain"] and cand["domain"].split(".")[0] == label:
                    row = cand
                    break
        fields = [
            "name", "domain", "website", "region", "location", "description", "source", "funding_round",
            "funding_amount_usd", "funding_date", "team_size", "batch", "article_url", "github_org", "ats", "domain_resolved",
        ]
        if row is None:
            cols = [f for f in fields if c.get(f) is not None]
            vals = [c[f] for f in cols]
            sql = f"INSERT INTO companies ({', '.join(cols)}, first_seen, last_seen) VALUES ({', '.join('?' * len(cols))}, ?, ?)"
            cur = self.conn.execute(sql, vals + [ts, ts])
            cid = cur.lastrowid
        else:
            cid = row["id"]
            # fill blanks only; never overwrite richer data with poorer data
            updates = {f: c[f] for f in fields if c.get(f) not in (None, "") and row[f] in (None, "", 0)}
            updates["last_seen"] = ts
            sets = ", ".join(f"{k}=?" for k in updates)
            self.conn.execute(f"UPDATE companies SET {sets} WHERE id=?", list(updates.values()) + [cid])
        if c.get("source"):
            self.conn.execute(
                "INSERT OR IGNORE INTO company_sources (company_id, source, ref, seen_at) VALUES (?,?,?,?)",
                (cid, c["source"], c.get("source_ref") or c.get("article_url") or "", ts),
            )
        self.conn.commit()
        return cid

    def companies_to_enrich(self, limit: int | None = None, stale_days: int = 14) -> list[sqlite3.Row]:
        sql = """SELECT * FROM companies WHERE website IS NOT NULL AND website != ''
                 AND (enriched_at IS NULL OR enriched_at < datetime('now', ?))
                 ORDER BY enriched_at IS NOT NULL, last_seen DESC"""
        if limit:
            sql += f" LIMIT {int(limit)}"
        return self.conn.execute(sql, (f"-{stale_days} days",)).fetchall()

    def mark_enriched(self, cid: int, **kw):
        kw["enriched_at"] = now()
        sets = ", ".join(f"{k}=?" for k in kw)
        self.conn.execute(f"UPDATE companies SET {sets} WHERE id=?", list(kw.values()) + [cid])
        self.conn.commit()

    # ---------- people ----------
    def upsert_person(self, cid: int, p: dict) -> int:
        name = " ".join((p.get("name") or "").split())
        if not name:
            return 0
        parts = name.split(" ")
        first = p.get("first_name") or parts[0]
        last = p.get("last_name") or (parts[-1] if len(parts) > 1 else "")
        row = self.conn.execute("SELECT * FROM people WHERE company_id=? AND lower(name)=lower(?)", (cid, name)).fetchone()
        if row is None:
            cur = self.conn.execute(
                """INSERT INTO people (company_id, name, first_name, last_name, title, linkedin, github, twitter, source, source_url, first_seen)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (cid, name, first, last, p.get("title"), p.get("linkedin"), p.get("github"), p.get("twitter"),
                 p.get("source"), p.get("source_url"), now()),
            )
            pid = cur.lastrowid
        else:
            pid = row["id"]
            updates = {k: p[k] for k in ("title", "linkedin", "github", "twitter") if p.get(k) and not row[k]}
            if updates:
                sets = ", ".join(f"{k}=?" for k in updates)
                self.conn.execute(f"UPDATE people SET {sets} WHERE id=?", list(updates.values()) + [pid])
        self.conn.commit()
        return pid

    def people_for(self, cid: int) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM people WHERE company_id=?", (cid,)).fetchall()

    # ---------- emails ----------
    def upsert_email(self, cid: int, email: str, kind: str, confidence: str, source: str,
                     person_id: int | None = None, mx_ok: int | None = None) -> bool:
        email = email.strip().lower()
        row = self.conn.execute("SELECT * FROM emails WHERE email=?", (email,)).fetchone()
        rank = {"found": 3, "pattern": 2, "guess": 1}
        if row is None:
            self.conn.execute(
                "INSERT INTO emails (company_id, person_id, email, kind, confidence, source, mx_ok, first_seen) VALUES (?,?,?,?,?,?,?,?)",
                (cid, person_id, email, kind, confidence, source, mx_ok, now()),
            )
            self.conn.commit()
            return True
        # upgrade confidence / attach person if we learned more
        updates = {}
        if rank.get(confidence, 0) > rank.get(row["confidence"], 0):
            updates.update(confidence=confidence, source=source)
        if person_id and not row["person_id"]:
            updates["person_id"] = person_id
        if mx_ok is not None and row["mx_ok"] is None:
            updates["mx_ok"] = mx_ok
        if updates:
            sets = ", ".join(f"{k}=?" for k in updates)
            self.conn.execute(f"UPDATE emails SET {sets} WHERE id=?", list(updates.values()) + [row["id"]])
            self.conn.commit()
        return False

    def emails_for(self, cid: int) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM emails WHERE company_id=?", (cid,)).fetchall()

    # ---------- jobs ----------
    def upsert_job(self, cid: int, j: dict) -> bool:
        if not j.get("url"):
            return False
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO jobs (company_id, title, url, location, is_intern, posted_at, first_seen) VALUES (?,?,?,?,?,?,?)",
            (cid, j.get("title"), j["url"], j.get("location"), int(bool(j.get("is_intern"))), j.get("posted_at"), now()),
        )
        if cur.rowcount == 0 and j.get("location"):  # boards edit locations (e.g. a role turns remote)
            self.conn.execute("UPDATE jobs SET location=? WHERE url=? AND COALESCE(location,'') != ?", (j["location"], j["url"], j["location"]))
        self.conn.commit()
        return cur.rowcount > 0

    # ---------- frontier (investor portfolio pages to crawl) ----------
    def seed_frontier(self, urls: list[str], kind: str):
        for u in urls:
            self.conn.execute("INSERT OR IGNORE INTO frontier (url, kind, found_from, added_at) VALUES (?,?,?,?)", (u, kind, "seed", now()))
        self.conn.commit()

    def add_frontier(self, url: str, kind: str, found_from: str) -> int:
        dom = url.split("//", 1)[-1].split("/", 1)[0].removeprefix("www.")
        if self.conn.execute("SELECT 1 FROM frontier WHERE url LIKE ? OR url LIKE ?", (f"%//{dom}%", f"%//www.{dom}%")).fetchone():
            return 0
        cur = self.conn.execute("INSERT OR IGNORE INTO frontier (url, kind, found_from, added_at) VALUES (?,?,?,?)", (url, kind, found_from, now()))
        self.conn.commit()
        return cur.rowcount

    def frontier_due(self, limit: int, recrawl_days: int = 7):
        return self.conn.execute(
            """SELECT * FROM frontier WHERE last_crawled IS NULL
               OR (status='ok' AND last_crawled < datetime('now', ?))
               OR (status!='ok' AND last_crawled < datetime('now', '-60 days'))
               ORDER BY last_crawled IS NOT NULL, kind='portfolio' DESC, id LIMIT ?""",
            (f"-{recrawl_days} days", limit),
        ).fetchall()

    def mark_frontier(self, url: str, found: int, status: str):
        self.conn.execute("UPDATE frontier SET last_crawled=?, companies_found=?, status=? WHERE url=?", (now(), found, status, url))
        self.conn.commit()

    # ---------- runs ----------
    def start_run(self) -> int:
        cur = self.conn.execute("INSERT INTO runs (started_at) VALUES (?)", (now(),))
        self.conn.commit()
        return cur.lastrowid

    def finish_run(self, run_id: int, stats: dict):
        self.conn.execute("UPDATE runs SET finished_at=?, stats=? WHERE id=?", (now(), json.dumps(stats), run_id))
        self.conn.commit()

    def stats(self) -> dict:
        q = lambda sql: self.conn.execute(sql).fetchone()[0]
        return {
            "companies": q("SELECT COUNT(*) FROM companies"),
            "companies_with_site": q("SELECT COUNT(*) FROM companies WHERE website IS NOT NULL"),
            "companies_enriched": q("SELECT COUNT(*) FROM companies WHERE enriched_at IS NOT NULL"),
            "companies_with_internship": q("SELECT COUNT(*) FROM companies WHERE has_internship=1"),
            "people": q("SELECT COUNT(*) FROM people"),
            "emails_total": q("SELECT COUNT(*) FROM emails"),
            "emails_found": q("SELECT COUNT(*) FROM emails WHERE confidence='found'"),
            "emails_pattern": q("SELECT COUNT(*) FROM emails WHERE confidence='pattern'"),
            "emails_guess": q("SELECT COUNT(*) FROM emails WHERE confidence='guess'"),
            "emails_personal_found": q("SELECT COUNT(*) FROM emails WHERE confidence='found' AND kind='personal'"),
            "jobs": q("SELECT COUNT(*) FROM jobs"),
            "funds_in_frontier": q("SELECT COUNT(*) FROM frontier"),
            "funds_crawled": q("SELECT COUNT(*) FROM frontier WHERE last_crawled IS NOT NULL"),
            "companies_too_big": q("SELECT COUNT(*) FROM companies WHERE status='too_big'"),
            "intern_jobs": q("SELECT COUNT(*) FROM jobs WHERE is_intern=1"),
        }
