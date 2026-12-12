"""Tracker settings, read from the repo-root .env (same file as the emailer)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

# The emailer is a plain script, not a package: make it importable so the tracker reuses its
# templates, CSV reader/writer and send function instead of copying them.
sys.path.insert(0, str(ROOT / "emailer"))


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _path(value: str) -> Path:
    p = Path(value)
    return p if p.is_absolute() else ROOT / p


DB_PATH = _path(os.getenv("TRACKER_DB", "data/outreach.db"))
# the Next.js UI, built by `npm run build` in tracker/web
STATIC = Path(__file__).resolve().parent / "web" / "out"

# Sheets the tracker shows. label=path pairs, comma separated.
_sheets = os.getenv("TRACKER_SHEETS", "Company_DB=sheets/Company_DB.csv,Startup_Contacts=sheets/Startup_Contacts.csv,"
                                       "Enriched_Contacts=sheets/Enriched_Contacts.csv")
SHEETS: dict[str, Path] = {}
for part in _sheets.split(","):
    if "=" in part:
        label, path = part.split("=", 1)
        p = _path(path.strip())
        # the contact finder's verified sheet appears once the finder has written it
        if label.strip() == "Enriched_Contacts" and not p.exists():
            continue
        SHEETS[label.strip()] = p

GMAIL_ADDRESS = (os.getenv("GMAIL_ADDRESS") or "").strip()
GMAIL_APP_PASSWORD = (os.getenv("GMAIL_APP_PASSWORD") or "").strip()
IMAP_HOST = "imap.gmail.com"

# First Gmail sync reads mail from this many days back; later syncs only read what is new.
SYNC_DAYS = _int("TRACKER_SYNC_DAYS", 400)
# A contact whose last email (first or follow-up) is older than this with no reply counts as "gone cold".
COLD_DAYS = _int("TRACKER_COLD_DAYS", 14)
# The follow-up campaign only picks contacts whose first email is at least this old.
FOLLOWUP_AFTER_DAYS = _int("TRACKER_FOLLOWUP_AFTER_DAYS", 5)
PORT = _int("TRACKER_PORT", 8765)

# Status values, in funnel order. "null" = never emailed.
STATUSES = ["null", "email_sent", "followup_sent", "replied", "interested", "interviewing", "offer", "dead_end", "bounced"]
# Statuses a reply analysis may set by itself (never on a contact whose status you set by hand).
AUTO_STATUSES = {"replied", "interested", "interviewing", "dead_end", "bounced"}
