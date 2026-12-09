"""Two-way link between the contact CSVs and the tracker DB.

The sheets stay the source of truth for who exists and their Status (the emailer reads them).
The tracker imports them, and every status change made in the UI or by reply analysis is written
straight back into the sheet's Status column.
"""
from __future__ import annotations

import threading

import email_sender as es  # emailer/email_sender.py, made importable by config

from . import config, db, events

_write_lock = threading.Lock()


def import_sheets() -> dict:
    """Read every sheet into the DB. Returns per-sheet row counts."""
    counts = {}
    with db.connect() as con:
        existing = {r["email"]: r for r in con.execute("SELECT email, status, status_source, csv_pending FROM contacts")}
        seen: set[str] = set()
        for label, path in config.SHEETS.items():
            if not path.exists():
                counts[label] = 0
                continue
            rows, _, _, _ = es.load_csv(str(path))
            n = 0
            for idx, row in enumerate(rows):
                email = (row.get("Email") or "").strip().lower()
                if not email or "@" not in email:
                    continue
                status = row.get("Status") or "null"
                if email in seen:
                    # same address on several rows: keep the furthest status, so it is never emailed twice
                    con.execute(
                        "UPDATE contacts SET status=? WHERE email=? AND csv_pending=0 AND ?>?",
                        (status, email, _rank(status), _rank_sql(con, email)),
                    )
                    continue
                seen.add(email)
                n += 1
                old = existing.get(email)
                if old is None:
                    con.execute(
                        "INSERT INTO contacts(email, name, company, sheet, row_idx, status, updated_at) VALUES(?,?,?,?,?,?,?)",
                        (email, row.get("Name", ""), row.get("Company", ""), label, idx, status, db.now()),
                    )
                    continue
                if old["csv_pending"]:
                    status = old["status"]  # our change has not reached the file yet: keep it
                source = old["status_source"] if status == old["status"] else "csv"
                con.execute(
                    "UPDATE contacts SET name=?, company=?, sheet=?, row_idx=?, status=?, status_source=? WHERE email=?",
                    (row.get("Name", ""), row.get("Company", ""), label, idx, status, source, email),
                )
            counts[label] = n
        db.set_meta(con, "imported_at", db.now())
    retry_pending()
    events.bump()
    return counts


def _rank(status: str) -> int:
    """null < unknown text < email_sent < followup_sent < ... (config.STATUSES order)."""
    if status == "null":
        return 0
    if status in config.STATUSES:
        return config.STATUSES.index(status) + 1
    return 1


def _rank_sql(con, email: str) -> int:
    row = con.execute("SELECT status FROM contacts WHERE email=?", (email,)).fetchone()
    return _rank(row["status"]) if row else 0


def _backup(path) -> None:
    """First write of the day keeps a copy of the sheet as it was: data/backups/<name>-<date>.csv."""
    import shutil
    from datetime import date

    target = config.ROOT / "data" / "backups" / f"{path.stem}-{date.today().isoformat()}{path.suffix}"
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


def _clean(row: dict) -> dict:
    return {k: v for k, v in row.items() if k is not None}


def write_statuses(updates: dict[str, str]) -> list[str]:
    """Write {email: status} into every sheet row with that email. Returns error messages (empty = all written)."""
    updates = {e.lower(): s for e, s in updates.items()}
    if not updates:
        return []
    errors: list[str] = []
    written: set[str] = set()
    with _write_lock:
        for label, path in config.SHEETS.items():
            if not path.exists():
                continue
            rows, cols, enc = es.read_csv_with_fallback(path)
            email_col = es.find_column(cols, "Email")
            status_col = es.find_column(cols, "Status")
            if not email_col:
                continue
            if not status_col:
                cols = cols + ["Status"]
                status_col = "Status"
            hits: set[str] = set()
            for row in rows:
                e = es.parse_first_email((row.get(email_col) or "").strip()).lower()
                if e in updates:
                    row[status_col] = updates[e]
                    hits.add(e)
            if not hits:
                continue
            _backup(path)
            try:
                es.save_csv(str(path), [_clean(r) for r in rows], cols, encoding=enc)
                written |= hits
            except PermissionError:
                errors.append(f"{path.name} is open in another program (Excel?): close it, the change is kept and retried")
    pending = [e for e in updates if e not in written]
    with db.connect() as con:
        if written:
            con.executemany("UPDATE contacts SET csv_pending=0 WHERE email=?", [(e,) for e in written])
        if errors:
            con.executemany("UPDATE contacts SET csv_pending=1 WHERE email=?", [(e,) for e in pending])
    return errors


def retry_pending() -> list[str]:
    with db.connect() as con:
        rows = con.execute("SELECT email, status FROM contacts WHERE csv_pending=1").fetchall()
    return write_statuses({r["email"]: r["status"] for r in rows}) if rows else []


def set_status(emails: list[str], status: str, source: str = "manual") -> list[str]:
    """Change status in the DB and the sheet. source=manual pins it against automatic changes."""
    emails = [e.lower() for e in emails]
    with db.connect() as con:
        con.executemany(
            "UPDATE contacts SET status=?, status_source=?, updated_at=? WHERE email=?",
            [(status, source, db.now(), e) for e in emails],
        )
        if status in {"dead_end", "bounced", "interested", "interviewing", "offer"} and source == "manual":
            con.executemany("UPDATE contacts SET needs_action=0 WHERE email=?", [(e,) for e in emails])
    errors = write_statuses({e: status for e in emails})
    events.bump()
    return errors


def add_contact(sheet: str, name: str, company: str, email: str) -> None:
    """Append a new row (Status null) to a sheet, e.g. an address a reply redirected to."""
    email = email.strip().lower()
    path = config.SHEETS[sheet]
    with db.connect() as con:
        if con.execute("SELECT 1 FROM contacts WHERE email=?", (email,)).fetchone():
            raise ValueError(f"{email} is already in the sheets")
    with _write_lock:
        rows, cols, enc = es.read_csv_with_fallback(path)
        _backup(path)
        row = {c: "" for c in cols}
        for key, value in (("Name", name), ("Company", company), ("Email", email), ("Status", "null")):
            col = es.find_column(cols, key)
            if col:
                row[col] = value
        rows.append(row)
        es.save_csv(str(path), [_clean(r) for r in rows], cols, encoding=enc)
    import_sheets()
