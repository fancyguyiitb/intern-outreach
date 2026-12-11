"""The CSV outputs, rebuilt from the DB (never appended blindly):

connections.csv        every contact ever found, ready first, with proof columns
connections_ready.csv  emailer format (Name, Company, Email, Status): ready contacts only; rows already in the
                       file keep their Status (the emailer may have written to it); new rows are appended

Writes go to a temp file then os.replace; a locked file (open in Excel) is skipped until the next cycle."""
from __future__ import annotations

import csv
import logging
import os
from pathlib import Path

from ..config import Settings
from ..db import Database, loads, now_iso

log = logging.getLogger("enricher.csv")

COLUMNS = [
    "email", "state", "verify_result", "verified_at", "origin", "contact_type", "priority",
    "name", "first_name", "last_name", "title", "role_bucket",
    "company", "domain", "company_type", "is_indian", "funding_stage", "size_hint", "company_score",
    "opening_title", "opening_url", "opening_source", "role_match",
    "personalization_hooks", "person_source_url", "email_source_url", "verify_detail", "first_seen", "updated_at",
]
READY_COLUMNS = ["Name", "Company", "Email", "Status"]
STATE_ORDER = {"ready": 0, "exported": 0, "parked": 1, "candidate": 2, "suppressed": 3, "invalid": 4}


def _atomic_write(path: Path, rows: list[dict], columns: list[str]) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        with tmp.open("w", encoding="utf-8-sig", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
            w.writeheader()
            for r in rows:
                w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in columns})
        os.replace(tmp, path)
        return True
    except PermissionError:
        log.warning("%s is locked (open in Excel?); will retry next cycle", path)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def hooks_for(company: dict, opening: dict | None) -> str:
    """1-2 short factual lines with their source, for the email template."""
    lines = []
    extra = loads(company.get("extra"), {})
    notes = extra.get("notes", {})
    if notes.get("amount") or notes.get("stage"):
        src = notes.get("publisher") or "funding news"
        amt = f"Raised {notes['amount']}" if notes.get("amount") else "Raised a round"
        stage = f" ({notes['stage']})" if notes.get("stage") else ""
        date = f", {notes['date']}" if notes.get("date") else ""
        lines.append(f"{amt}{stage}{date} ({src})")
    elif notes.get("batch"):
        lines.append(f"YC {notes['batch']}" + (f", team of {notes['team_size']}" if notes.get("team_size") else ""))
    if opening and opening.get("title"):
        skills = loads(opening.get("skills"), [])
        sk = f" ({', '.join(skills[:3])})" if skills else ""
        lines.append(f"Hiring: {opening['title']}{sk}" + (f" [{opening.get('source')}]" if opening.get("source") else ""))
    elif extra.get("one_line"):
        lines.append(extra["one_line"][:120])
    return " | ".join(lines[:2])


async def collect_rows(db: Database) -> list[dict]:
    rows = await db.fetchall(
        "SELECT c.*, p.full_name, p.first_name, p.last_name, p.title AS person_title, p.role_bucket, p.source_url AS person_source_url, "
        "co.name AS company_name, co.domain AS company_domain, co.company_type, co.is_indian, co.funding_stage, co.size_hint, co.company_score, co.extra "
        "FROM contacts c JOIN companies co ON co.id=c.company_id LEFT JOIN people p ON p.id=c.person_id "
        "WHERE c.state != 'candidate'"
    )
    out = []
    best_openings: dict[int, dict] = {}
    for r in rows:
        r = dict(r)
        cid = r["company_id"]
        if cid not in best_openings:
            o = await db.fetchone("SELECT title,url,source,role_match,skills FROM openings WHERE company_id=? ORDER BY role_match DESC NULLS LAST, is_internship DESC LIMIT 1", (cid,))
            best_openings[cid] = dict(o) if o else {}
        o = best_openings[cid]
        company = {"extra": r["extra"], "name": r["company_name"]}
        out.append({
            "email": r["email"], "state": r["state"], "verify_result": r["verify_result"], "verified_at": r["verified_at"], "origin": r["origin"],
            "contact_type": r["contact_type"], "priority": r["priority"], "name": r["full_name"], "first_name": r["first_name"], "last_name": r["last_name"],
            "title": r["person_title"], "role_bucket": r["role_bucket"], "company": r["company_name"], "domain": r["company_domain"],
            "company_type": r["company_type"], "is_indian": r["is_indian"], "funding_stage": r["funding_stage"], "size_hint": r["size_hint"],
            "company_score": r["company_score"], "opening_title": o.get("title"), "opening_url": o.get("url"), "opening_source": o.get("source"),
            "role_match": o.get("role_match"), "personalization_hooks": hooks_for(company, o or None), "person_source_url": r["person_source_url"],
            "email_source_url": r["origin_url"], "verify_detail": r["verify_detail"], "first_seen": r["created_at"], "updated_at": r["updated_at"],
        })
    out.sort(key=lambda x: (STATE_ORDER.get(x["state"], 9), -(x["priority"] or 0), x["company"] or ""))
    return out


def _read_ready_existing(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    out: dict[str, dict] = {}
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            e = (row.get("Email") or "").strip().lower()
            if e:
                out[e] = {k: (row.get(k) or "") for k in READY_COLUMNS}
    return out


async def write_all(settings: Settings, db: Database) -> dict:
    """Rebuild connections.csv and append new ready rows to connections_ready.csv. Returns counts."""
    rows = await collect_rows(db)
    ready_path = settings.ready_csv
    existing = _read_ready_existing(ready_path)
    added: list[str] = []
    merged = dict(existing)
    for r in rows:
        if r["state"] not in ("ready", "exported") or r["email"] in merged:
            continue
        if r["contact_type"] != "person":
            continue  # generic inboxes stay in connections.csv only; the emailer template is written to a person
        merged[r["email"]] = {"Name": r["name"] or "", "Company": r["company"] or "", "Email": r["email"], "Status": "null"}
        added.append(r["email"])
    ok_ready = True
    if added or not ready_path.exists():
        ok_ready = _atomic_write(ready_path, list(merged.values()), READY_COLUMNS)
    if ok_ready and added:
        ts = now_iso()
        for chunk in range(0, len(added), 400):
            part = added[chunk:chunk + 400]
            await db.execute(f"UPDATE contacts SET state='exported', exported_at=?, updated_at=? WHERE state='ready' AND email IN ({','.join('?' * len(part))})",
                             (ts, ts, *part))
        added_set = set(added)
        for r in rows:
            if r["email"] in added_set and r["state"] == "ready":
                r["state"] = "exported"
    ok_all = _atomic_write(settings.connections_csv, rows, COLUMNS)
    await db.set_meta("export:last_csv_write", now_iso())
    return {"rows": len(rows), "ready_total": len(merged), "ready_added": len(added), "connections_written": ok_all, "ready_written": ok_ready}
