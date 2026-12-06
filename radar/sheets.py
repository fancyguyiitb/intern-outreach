"""The two output sheets.

sheets/Startup_Contacts.csv    Name,Company,Email,Status  (exact cold-emailer format)
sheets/Intern_Applications.csv one row per internship posting or internship lead, with links and contacts

Both are merged, never overwritten: existing rows keep their position and Status/Notes,
new rows are appended. The emailer works on row-index ranges, so order must stay stable.
"""
from __future__ import annotations

import csv
import logging
import re
from datetime import date
from pathlib import Path

from .config import ROOT
from .db import DB
from .roles import is_tech, remote_scope
from .sources.remote import UNPAID
from .util import GENERIC_TOKENS

log = logging.getLogger("radar.sheets")

SHEETS = ROOT / "sheets"
CONTACTS = SHEETS / "Startup_Contacts.csv"
INTERNS = SHEETS / "Intern_Applications.csv"
MAIN_EMAILER_SHEET = SHEETS / "Company_DB.csv"

CONTACT_COLS = ["Name", "Company", "Email", "Status"]
INTERN_COLS = [
    "Status", "Notes", "Application_Record", "Type", "Company", "Role", "Location", "Region", "Remote", "Apply_Link", "Careers_Page", "Website",
    "Source_Link", "Funding", "Team_Size", "About", "Contact_Name", "Contact_Title", "Contact_Email",
    "Contact_Confidence", "Contact_LinkedIn", "Hiring_Email", "Posted", "First_Seen", "Last_Seen",
]

# generic mailboxes worth writing to about an internship; everything else generic is dropped
HIRING_TOKENS = {
    "jobs", "job", "careers", "career", "hiring", "hire", "talent", "recruiting", "recruitment", "recruit", "recruiter",
    "people", "hr", "team", "hello", "hi", "hey", "info", "contact", "founders", "founder", "join", "joinus", "work",
    "apply", "applications", "intern", "interns", "internship", "internships", "workwithus", "humans",
}
FREEMAIL = {"gmail.com", "outlook.com", "hotmail.com", "yahoo.com", "protonmail.com", "proton.me", "icloud.com", "hey.com", "me.com", "pm.me", "live.com"}
BLOCKED_DOMAINS = {"ycombinator.com", "workatastartup.com", "greenhouse.io", "lever.co", "ashbyhq.com", "sentry.io"}
SENIOR_RE = re.compile(r"\b(co-?founder|founder|ceo|cto|coo|chief|head of|vp|director|founding|recruit|talent|people)\b", re.I)
CONF_RANK = {"found": 3, "pattern": 2, "guess": 1}
ATS_BOARD = {
    "greenhouse": "https://boards.greenhouse.io/{}", "lever": "https://jobs.lever.co/{}", "ashby": "https://jobs.ashbyhq.com/{}",
    "workable": "https://apply.workable.com/{}", "recruitee": "https://{}.recruitee.com",
}


def _tokens(local: str) -> list[str]:
    return [t for t in re.split(r"[^a-z]+", local.lower()) if t]


def _same_org(email_domain: str, company_domain: str | None) -> bool:
    if not company_domain:
        return False
    if email_domain == company_domain or email_domain.endswith("." + company_domain):
        return True
    return email_domain.split(".")[0] == company_domain.split(".")[0]


NOT_NAMES = {"test", "testbed", "demo", "office", "admin", "dev", "devs", "ops", "it", "biz", "mail", "inbox", "me", "us"}


def _first_name_from_local(local: str) -> str:
    """'jennifer.herrmann' -> 'Jennifer', 'pranav' -> 'Pranav'. Returns '' when the local part does not
    look like a first name ('kkeating', 'testbed'), so the row falls back to 'Team'."""
    parts = [t for t in re.split(r"[._\-+\d]+", local.lower()) if len(t) >= 2]
    if not parts:
        return ""
    first = parts[0]
    if first in NOT_NAMES or first in GENERIC_TOKENS:
        return ""
    if len(parts) == 1:
        # a lone token is only trusted when short and not 'initial + surname' (kkeating, jsmith)
        if len(first) > 9 or not re.search(r"[aeiouy]", first[:3]) or first[0] == first[1]:
            return ""
    return first.capitalize()


def _read(path: Path) -> tuple[list[dict], list[str]]:
    if not path.exists():
        return [], []
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            with path.open(newline="", encoding=enc) as fh:
                r = csv.DictReader(fh)
                return list(r), list(r.fieldnames or [])
        except UnicodeDecodeError:
            continue
    return [], []


def _write(path: Path, cols: list[str], rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    try:
        tmp.replace(path)
        return path
    except PermissionError:  # file open in Excel
        alt = path.with_name(path.stem + "_new.csv")
        tmp.replace(alt)
        log.warning("%s is open in another program; wrote %s instead", path.name, alt.name)
        return alt


# ---------------------------------------------------------------- contacts
def contact_candidates(db: DB, min_confidence: str = "pattern", max_personal_per_company: int = 3) -> list[dict]:
    """Best outreach emails per company, ranked; generic mailboxes only if hiring-related."""
    min_rank = CONF_RANK[min_confidence]
    rows = db.conn.execute(
        """SELECT e.email, e.kind, e.confidence, e.source, c.id cid, c.name company, c.domain, c.has_internship,
                  p.name person, p.title
           FROM emails e JOIN companies c ON c.id=e.company_id LEFT JOIN people p ON p.id=e.person_id
           WHERE (p.id IS NULL OR p.source != 'website_mention') AND COALESCE(c.status,'') != 'too_big'"""
    ).fetchall()
    by_co: dict[int, list] = {}
    for r in rows:
        if CONF_RANK.get(r["confidence"], 0) < min_rank:
            continue
        email = r["email"].lower()
        local, dom = email.split("@", 1)
        if dom in BLOCKED_DOMAINS:
            continue
        # site-scraped / inferred emails must belong to the company; HN/SEC posts may use any address
        if r["source"] in ("website", "github", "inferred") and not _same_org(dom, r["domain"]):
            continue
        if dom in FREEMAIL and r["source"] not in ("hn_hiring", "sec_formd", "github"):
            continue
        if r["kind"] == "generic" and not (set(_tokens(local)) & HIRING_TOKENS):
            continue
        score = CONF_RANK[r["confidence"]] * 10
        if r["kind"] == "personal":
            score += 5 + (4 if r["title"] and SENIOR_RE.search(r["title"]) else 0) + (1 if r["person"] else 0)
        by_co.setdefault(r["cid"], []).append((score, r))
    out = []
    for cid, items in by_co.items():
        items.sort(key=lambda x: -x[0])
        personal = [r for _, r in items if r["kind"] == "personal"][:max_personal_per_company]
        generic = [r for _, r in items if r["kind"] == "generic"][:1]
        for r in personal + generic:
            local = r["email"].split("@")[0]
            if r["kind"] == "generic":
                name = "Team"
            else:
                name = r["person"] or _first_name_from_local(local) or "Team"
            out.append({
                "Name": name, "Company": r["company"], "Email": r["email"].lower(), "Status": "null",
                "_prio": (-(r["has_internship"] or 0), -CONF_RANK[r["confidence"]], r["kind"] != "personal", r["company"].lower()),
            })
    out.sort(key=lambda x: x["_prio"])
    return out


def write_contacts(db: DB, min_confidence: str = "pattern") -> tuple[Path, int, int]:
    existing, _ = _read(CONTACTS)
    main, _ = _read(MAIN_EMAILER_SHEET)
    known = {(r.get("Email") or "").strip().lower() for r in existing}
    already_emailed = {(r.get("Email") or "").strip().lower() for r in main}
    rows = [{c: (r.get(c) or "") for c in CONTACT_COLS} for r in existing]
    for r in rows:
        r["Status"] = r["Status"] or "null"
    added = 0
    for cand in contact_candidates(db, min_confidence):
        if cand["Email"] in known or cand["Email"] in already_emailed:
            continue
        known.add(cand["Email"])
        rows.append({c: cand[c] for c in CONTACT_COLS})
        added += 1
    path = _write(CONTACTS, CONTACT_COLS, rows)
    return path, len(rows), added


# ---------------------------------------------------------------- internships
def _best_contacts(db: DB, cid: int) -> tuple[dict | None, str]:
    rows = db.conn.execute(
        """SELECT e.email, e.kind, e.confidence, p.name, p.title, p.linkedin FROM emails e
           LEFT JOIN people p ON p.id=e.person_id
           WHERE e.company_id=? AND (p.id IS NULL OR p.source != 'website_mention')""",
        (cid,),
    ).fetchall()
    best, best_score, hiring = None, -1, ""
    for r in rows:
        local = r["email"].split("@")[0]
        if r["kind"] == "generic":
            if not hiring and set(_tokens(local)) & HIRING_TOKENS:
                hiring = r["email"]
            continue
        s = CONF_RANK.get(r["confidence"], 0) * 10 + (5 if r["title"] and SENIOR_RE.search(r["title"]) else 0) + (1 if r["name"] else 0)
        if s > best_score:
            best, best_score = r, s
    if best is None:  # fall back to a person without email (LinkedIn only)
        p = db.conn.execute(
            "SELECT name, title, linkedin FROM people WHERE company_id=? AND source != 'website_mention' ORDER BY (linkedin IS NULL), (title IS NULL) LIMIT 1",
            (cid,),
        ).fetchone()
        if p:
            best = {"email": "", "confidence": "", "name": p["name"], "title": p["title"], "linkedin": p["linkedin"]}
    return (dict(best) if best else None), hiring


def _funding(c) -> str:
    parts = []
    if c["funding_round"]:
        parts.append(c["funding_round"])
    if c["funding_amount_usd"]:
        parts.append(f"${c['funding_amount_usd'] / 1e6:.1f}M")
    return " ".join(parts)


def _company_fields(db: DB, c, today: str) -> dict:
    contact, hiring = _best_contacts(db, c["id"])
    board = ""
    if c["ats"] and ":" in c["ats"]:
        kind, token = c["ats"].split(":", 1)
        board = ATS_BOARD.get(kind, "").format(token) if kind in ATS_BOARD else ""
    return {
        "Company": c["name"], "Region": c["region"] or "", "Website": c["website"] or "",
        "Careers_Page": c["careers_url"] or board, "Source_Link": c["article_url"] or "",
        "Funding": _funding(c), "Team_Size": c["team_size"] or "", "About": (c["description"] or "")[:300],
        "Contact_Name": (contact or {}).get("name") or "", "Contact_Title": ((contact or {}).get("title") or "")[:80],
        "Contact_Email": (contact or {}).get("email") or "", "Contact_Confidence": (contact or {}).get("confidence") or "",
        "Contact_LinkedIn": (contact or {}).get("linkedin") or "", "Hiring_Email": hiring, "Last_Seen": today,
    }


def write_internships(db: DB) -> tuple[Path, int, int]:
    today = date.today().isoformat()
    existing, _ = _read(INTERNS)
    keyed: dict[str, dict] = {}
    order: list[str] = []

    def key_of(r: dict) -> str:
        return ("post:" + r["Apply_Link"]) if r.get("Type") == "Posting" else ("lead:" + (r.get("Company") or "").lower())

    for r in existing:
        row = {c: (r.get(c) or "") for c in INTERN_COLS}
        k = key_of(row)
        if k not in keyed:
            keyed[k] = row
            order.append(k)
    added = 0

    def upsert(k: str, fresh: dict):
        nonlocal added
        if k in keyed:
            keep = {c: keyed[k][c] for c in ("Status", "Notes", "Application_Record", "First_Seen")}
            keyed[k].update(fresh)
            keyed[k].update({c: v for c, v in keep.items() if v})
        else:
            fresh.setdefault("Status", "")
            fresh.setdefault("Notes", "")
            fresh["First_Seen"] = today
            keyed[k] = {c: fresh.get(c, "") for c in INTERN_COLS}
            order.append(k)
            added += 1

    companies = {c["id"]: c for c in db.conn.execute("SELECT * FROM companies")}
    posted_cos, live = set(), set()
    for j in db.conn.execute("SELECT * FROM jobs WHERE is_intern=1 ORDER BY first_seen"):
        c = companies.get(j["company_id"])
        if not c:
            continue
        title = j["title"] or ""
        # tech roles only; Simplify's list is tech-only already, so its terse titles ("Speech Intern") count
        if not (is_tech(title) or c["source"] == "simplify") or UNPAID.search(title):
            continue
        remote = remote_scope(j["location"], title)
        if c["status"] == "too_big" and not remote:
            continue  # big companies stay out, except for remote internships, which are rare enough to keep
        posted_cos.add(c["id"])
        live.add("post:" + j["url"])
        fresh = _company_fields(db, c, today)
        fresh.update({"Type": "Posting", "Role": title, "Location": j["location"] or "", "Remote": remote,
                      "Apply_Link": j["url"], "Posted": j["posted_at"] or ""})
        upsert("post:" + j["url"], fresh)
    for c in companies.values():
        if not c["has_internship"] or c["id"] in posted_cos or c["status"] == "too_big" or c["source"] in ("simplify", "himalayas"):
            continue
        fresh = _company_fields(db, c, today)
        hn_post = c["article_url"] if c["source"] == "hn_hiring" else ""
        apply = fresh["Careers_Page"] or hn_post or c["website"] or c["article_url"] or ""
        role = "Internship mentioned in HN hiring post" if c["source"] == "hn_hiring" else "Internship mentioned on company site"
        fresh.update({"Type": "Lead", "Role": role, "Location": c["location"] or "", "Apply_Link": apply, "Posted": c["funding_date"] or ""})
        upsert("lead:" + c["name"].lower(), fresh)
    # drop postings that no longer qualify (non-tech, unpaid) unless you already wrote something on them
    order = [k for k in order if not k.startswith("post:") or k in live or keyed[k]["Status"] or keyed[k]["Notes"]]
    rows = [keyed[k] for k in order]
    # statuses written by the applier live in the DB, so a concurrent crawler export never loses them
    has_apps = db.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='applications'").fetchone()
    if has_apps:
        app_cols = {r[1] for r in db.conn.execute("PRAGMA table_info(applications)")}
        rec_col = "record_path" if "record_path" in app_cols else "NULL AS record_path"
        apps = {r["apply_link"]: r for r in db.conn.execute(
            f"SELECT apply_link, status, submitted_at, attempted_at, detail, {rec_col} FROM applications")}
        for r in rows:
            app = apps.get(r["Apply_Link"])
            if not app:
                continue
            if app["record_path"] and not r["Application_Record"]:
                r["Application_Record"] = app["record_path"]  # answers, cover letter, contact, screenshots
            if app["status"] in ("applied", "unconfirmed") and r["Notes"].startswith(("applier", "needs your input")):
                r["Notes"] = ""  # resolved
            if not r["Status"] and app["status"] in ("applied", "closed", "skipped", "unconfirmed"):
                when = (app["submitted_at"] or app["attempted_at"] or "")[:10]
                r["Status"] = f"{app['status']} {when}".strip()
            elif app["status"] in ("failed", "needs_input") and (not r["Notes"] or r["Notes"].startswith(("applier", "needs your input"))):
                # these stay retryable: Status stays empty, the reason goes to Notes
                head = "needs your input: " if app["status"] == "needs_input" else "applier failed: "
                r["Notes"] = (head + (app["detail"] or ""))[:200]
    path = _write(INTERNS, INTERN_COLS, rows)
    return path, len(rows), added
