"""The two outputs, rebuilt from the DB (never appended blindly):

data/enricher/connections.csv    every contact ever found, proven first, with evidence level and proof columns
sheets/Enriched_Contacts.csv     the verified sheet, in the emailer's exact format (Name, Company, Email, Status):
                                 only people at evidence level L1-L4, best first.

Status column (the emailer and tracker own it; we only ever touch two values):
  "null"         ready to email (the emailer's "not sent yet")
  "wait_canary"  the domain's format is proven but no address in it has been delivered yet: one canary per
                 domain is "null"; the rest wait. When the canary is delivered (tracker, 72 h, no bounce) the
                 waiting rows flip to "null"; if it bounces they become "withdrawn".
  "withdrawn"    the contact lost its proof before being emailed (bounce at the domain, new evidence)
Any other Status (email_sent, replied, ...) is never changed. The emailer rewrites any sheet whose header is
not exactly the 4 columns, so the details live in connections.csv only.
Writes go to a temp file + os.replace; a file locked by Excel is skipped until the next cycle."""
from __future__ import annotations

import csv
import logging
import os
from pathlib import Path

from ..config import Settings
from ..db import Database, loads, now_iso

log = logging.getLogger("enricher.csv")

COLUMNS = [
    "email", "state", "evidence_level", "evidence", "canary", "verify_result", "verified_at", "origin", "contact_type", "priority",
    "name", "first_name", "last_name", "title", "role_bucket", "person_origin",
    "company", "domain", "company_type", "is_indian", "funding_stage", "size_hint", "company_score",
    "opening_title", "opening_url", "opening_source", "role_match",
    "personalization_hooks", "person_source_url", "email_source_url", "first_seen", "updated_at",
]
READY_COLUMNS = ["Name", "Company", "Email", "Status"]
READY_LEVELS = ("L1", "L2", "L3", "L4")
OWNED = ("null", "wait_canary", "withdrawn", "")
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
    lines = []
    extra = loads(company.get("extra"), {})
    notes = extra.get("notes", {})
    if notes.get("amount") or (notes.get("stage") and notes.get("stage") != "yc"):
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
        "SELECT c.*, p.full_name, p.first_name, p.last_name, p.title AS person_title, p.role_bucket, p.source_url AS person_source_url, p.origin AS person_origin, "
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
            "id": r["id"], "email": r["email"], "state": r["state"], "evidence_level": r["evidence_level"], "evidence": r["evidence_detail"],
            "canary": "" if r["canary"] is None else ("yes" if r["canary"] else "wait"),
            "verify_result": r["verify_result"], "verified_at": r["verified_at"], "origin": r["origin"],
            "contact_type": r["contact_type"], "priority": r["priority"], "name": r["full_name"], "first_name": r["first_name"], "last_name": r["last_name"],
            "title": r["person_title"], "role_bucket": r["role_bucket"], "person_origin": r["person_origin"], "company": r["company_name"],
            "domain": r["company_domain"], "company_type": r["company_type"], "is_indian": r["is_indian"], "funding_stage": r["funding_stage"],
            "size_hint": r["size_hint"], "company_score": r["company_score"], "opening_title": o.get("title"), "opening_url": o.get("url"),
            "opening_source": o.get("source"), "role_match": o.get("role_match"), "personalization_hooks": hooks_for(company, o or None),
            "person_source_url": r["person_source_url"], "email_source_url": r["origin_url"], "first_seen": r["created_at"], "updated_at": r["updated_at"],
        })
    out.sort(key=lambda x: (STATE_ORDER.get(x["state"], 9), (x["evidence_level"] or "L9"), -(x["priority"] or 0), x["company"] or ""))
    return out


def read_sheet(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        return [{k: (row.get(k) or "") for k in READY_COLUMNS} for row in csv.DictReader(fh) if (row.get("Email") or "").strip()]


async def assign_canaries(db: Database, enabled: bool) -> None:
    """Per domain: if the domain has no delivered address in its format yet, exactly one L3 contact
    (highest priority) is the canary; every other L3 contact there waits. L1/L2/L4 never wait."""
    await db.execute("UPDATE contacts SET canary=NULL WHERE evidence_level IS NULL OR evidence_level != 'L3' OR state NOT IN ('ready','exported')")
    if not enabled:
        await db.execute("UPDATE contacts SET canary=NULL WHERE evidence_level='L3'")
        return
    rows = await db.fetchall(
        "SELECT c.id, c.state, c.exported_at, c.priority, c.canary, lower(substr(c.email, instr(c.email,'@')+1)) AS dom, "
        "COALESCE(ep.confirmed,0) AS confirmed FROM contacts c LEFT JOIN email_patterns ep ON ep.domain=lower(substr(c.email, instr(c.email,'@')+1)) "
        "WHERE c.evidence_level='L3' AND c.state IN ('ready','exported') AND c.contact_type='person'")
    by_dom: dict[str, list] = {}
    for r in rows:
        by_dom.setdefault(r["dom"], []).append(dict(r))
    for dom, items in by_dom.items():
        if any(i["confirmed"] for i in items):
            for i in items:
                if i["canary"] is not None:
                    await db.execute("UPDATE contacts SET canary=NULL WHERE id=?", (i["id"],))
            continue
        # keep an existing canary if there is one, else the best-priority contact
        current = [i for i in items if i["canary"] == 1]
        chosen = current[0]["id"] if current else sorted(items, key=lambda i: -(i["priority"] or 0))[0]["id"]
        for i in items:
            want = 1 if i["id"] == chosen else 0
            if i["canary"] != want:
                await db.execute("UPDATE contacts SET canary=? WHERE id=?", (want, i["id"]))


async def write_all(settings: Settings, db: Database) -> dict:
    """Rebuild connections.csv and the verified sheet. Returns counts."""
    await assign_canaries(db, settings.proof.canary)
    rows = await collect_rows(db)
    sheet_path = settings.ready_csv
    by_email = {r["email"]: r for r in rows}
    # re-read right before writing so a Status the emailer just wrote is not lost
    existing = read_sheet(sheet_path)
    known = {r["Email"].strip().lower() for r in existing}
    out_rows: list[dict] = []
    flipped = withdrawn = 0
    for r in existing:
        e = r["Email"].strip().lower()
        status = r["Status"].strip()
        c = by_email.get(e)
        provable = bool(c and c["state"] in ("ready", "exported") and c["evidence_level"] in READY_LEVELS)
        if status in OWNED:
            if not provable:
                if status != "withdrawn":
                    withdrawn += 1
                status = "withdrawn"
            else:
                new = "wait_canary" if c["canary"] == "wait" else "null"
                if new != status:
                    flipped += 1
                status = new
        out_rows.append({"Name": r["Name"], "Company": r["Company"], "Email": r["Email"], "Status": status})
    added: list[str] = []
    for r in rows:
        if r["email"] in known or r["state"] not in ("ready", "exported") or r["evidence_level"] not in READY_LEVELS:
            continue
        if r["contact_type"] != "person" or not r["name"]:
            continue  # the emailer's template greets a person by name
        out_rows.append({"Name": r["name"], "Company": r["company"] or "", "Email": r["email"],
                         "Status": "wait_canary" if r["canary"] == "wait" else "null"})
        added.append(r["email"])
    ok_sheet = True
    if added or flipped or withdrawn or not sheet_path.exists():
        ok_sheet = _atomic_write(sheet_path, out_rows, READY_COLUMNS)
    if ok_sheet and added:
        ts = now_iso()
        for i in range(0, len(added), 400):
            part = added[i:i + 400]
            await db.execute(f"UPDATE contacts SET state='exported', exported_at=?, updated_at=? WHERE state='ready' AND email IN ({','.join('?' * len(part))})",
                             (ts, ts, *part))
        added_set = set(added)
        for r in rows:
            if r["email"] in added_set:
                r["state"] = "exported"
    ok_all = _atomic_write(settings.connections_csv, rows, COLUMNS)
    await db.set_meta("export:last_csv_write", now_iso())
    levels: dict[str, int] = {}
    for r in rows:
        levels[r["evidence_level"] or "-"] = levels.get(r["evidence_level"] or "-", 0) + 1
    return {"rows": len(rows), "sheet_rows": len(out_rows), "sheet_added": len(added), "status_flipped": flipped,
            "withdrawn": withdrawn, "levels": levels, "connections_written": ok_all, "sheet_written": ok_sheet}
