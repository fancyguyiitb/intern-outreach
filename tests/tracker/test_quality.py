"""Email quality: which sent addresses were real, per list and per proof level."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest

from tracker import quality

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
OLD = (NOW - timedelta(days=30)).isoformat()
NEW = (NOW - timedelta(hours=5)).isoformat()


@pytest.mark.parametrize("delivery,sent_at,expected", [
    ("delivered", OLD, "good"), ("delivered", NEW, "pending"), ("replied", NEW, "good"),
    ("bounced_not_found", OLD, "bad_address"), ("bounced_unreachable", OLD, "bad_address"),
    ("bounced_blocked", OLD, "blocked"), ("bounced_mailbox_full", OLD, "other"), ("delayed", OLD, "pending"),
    ("sent_unseen", NEW, "pending"), ("sent_unseen", OLD, "unknown"), ("not_sent", OLD, None),
])
def test_buckets(delivery, sent_at, expected):
    assert quality.bucket(delivery, sent_at, NOW) == expected


@pytest.fixture
def tracker_db(tmp_path, monkeypatch):
    path = tmp_path / "outreach.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE contacts(email TEXT PRIMARY KEY, sheet TEXT, status TEXT, delivery TEXT, first_sent_at TEXT, last_sent_at TEXT);
        CREATE TABLE sent_emails(contact_email TEXT, sent_at TEXT, mode TEXT);
    """)
    old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
    rows = [("a@x.com", "Company_DB", "email_sent", "delivered", old, None), ("b@x.com", "Company_DB", "email_sent", "bounced_not_found", old, None),
            ("c@y.com", "Company_DB", "email_sent", "bounced_blocked", old, None), ("d@y.com", "Company_DB", "replied", "replied", old, None),
            ("e@x.com", "Company_DB", "null", "not_sent", None, None),
            # a recent follow-up must not make an old, delivered address "pending"
            ("f@x.com", "Company_DB", "followup_sent", "delivered", old, datetime.now(timezone.utc).isoformat()),
            # finder sheet: a hold marker is not a send; a fresh send not yet in Gmail is pending, not unknown
            ("g@z.in", "Enriched_Contacts", "wait_canary", "sent_unseen", None, None),
            ("h@z.in", "Enriched_Contacts", "email_sent", "not_sent", None, None)]
    con.executemany("INSERT INTO contacts VALUES(?,?,?,?,?,?)", rows)
    con.execute("INSERT INTO sent_emails VALUES('h@z.in', ?, 'live')", (datetime.now(timezone.utc).isoformat(),))
    con.commit()
    con.close()

    @contextmanager
    def connect():
        c = sqlite3.connect(path)
        c.row_factory = sqlite3.Row
        try:
            yield c
        finally:
            c.close()

    monkeypatch.setattr(quality.db, "connect", connect)
    monkeypatch.setattr(quality, "_finder_breakdown", lambda rows: ([], []))
    return path


def test_email_quality_per_sheet(tracker_db):
    q = quality.email_quality()
    by = {r["sheet"]: r for r in q["by_sheet"]}
    c = by["Company_DB"]
    assert (c["sent"], c["good"], c["bad_address"], c["blocked"], c["pending"]) == (5, 3, 1, 1, 0)
    assert c["accuracy"] == 0.75 and c["delivery_rate"] == 0.6          # 3/(3+1) and 3/(3+1+1)
    e = by["Enriched_Contacts"]
    assert e["sent"] == 1 and e["pending"] == 1 and e["accuracy"] is None   # g@ (wait_canary) is not a send
    assert q["worst_domains"][0]["domain"] == "x.com"


def test_hold_markers_are_never_sends():
    from tracker.delivery import NOT_SENT_STATUSES

    assert {"null", "wait_canary", "withdrawn"} <= set(NOT_SENT_STATUSES)
