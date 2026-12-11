"""Read-only bridge to the existing tools (emailer sheets + tracker outreach.db):
  existing_contacts()  -> emails and (name, domain) pairs already in my sender, for dedupe
  pull_events(since)   -> bounces / replies / dead-ends the tracker recorded, for the feedback loop
Nothing here ever writes to sheets/ or data/outreach.db."""
from __future__ import annotations

import csv
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..config import ROOT, Settings
from ..db import connect_readonly
from ..extract.emails import email_domain, is_free_mail
from ..net.denylist import registrable_domain

log = logging.getLogger("enricher.sender")

# tracker contact statuses that mean "never email this address again"
STOP_STATUSES = {"replied", "interested", "interviewing", "offer", "dead_end", "bounced"}


@dataclass
class Existing:
    emails: set[str] = field(default_factory=set)
    name_domain: set[tuple[str, str]] = field(default_factory=set)
    loaded_at: float = 0.0


@dataclass
class Event:
    email: str
    kind: str        # bounce | reply | unsubscribe | status
    ts: str
    raw: str


class SenderAdapter:
    _cache: Existing | None = None
    _cache_ttl = 300.0

    def __init__(self, settings: Settings):
        self.settings = settings

    def _sheet_paths(self) -> list[Path]:
        out = []
        for p in self.settings.export.dedupe_sheets:
            path = Path(p)
            out.append(path if path.is_absolute() else ROOT / path)
        return out

    def _tracker_db(self) -> Path:
        p = Path(self.settings.export.tracker_db)
        return p if p.is_absolute() else ROOT / p

    def existing_contacts(self, *, refresh: bool = False) -> Existing:
        c = SenderAdapter._cache
        if c and not refresh and time.time() - c.loaded_at < self._cache_ttl:
            return c
        ex = Existing(loaded_at=time.time())
        for path in self._sheet_paths():
            if not path.exists():
                continue
            try:
                with path.open("r", encoding="utf-8-sig", newline="") as fh:
                    for row in csv.DictReader(fh):
                        email = (row.get("Email") or "").strip().lower().split(",")[0].split(";")[0]
                        name = (row.get("Name") or "").strip().lower()
                        if email and "@" in email:
                            ex.emails.add(email)
                            if name and not is_free_mail(email):
                                ex.name_domain.add((name, registrable_domain(email_domain(email))))
            except OSError as exc:
                log.warning("cannot read %s: %s", path, exc)
        con = connect_readonly(self._tracker_db())
        if con is not None:
            try:
                for r in con.execute("SELECT email, name FROM contacts"):
                    e = (r["email"] or "").lower()
                    if e:
                        ex.emails.add(e)
                        if r["name"] and not is_free_mail(e):
                            ex.name_domain.add((r["name"].strip().lower(), registrable_domain(email_domain(e))))
            except Exception as exc:
                log.warning("tracker db read failed: %s", exc)
            finally:
                con.close()
        SenderAdapter._cache = ex
        return ex

    def pull_events(self, since: str | None) -> list[Event]:
        """Final bounces (messages.direction='bounce' AND bounce_final=1) and stop statuses from the tracker."""
        con = connect_readonly(self._tracker_db())
        if con is None:
            return []
        out: list[Event] = []
        try:
            cols = {r["name"] for r in con.execute("PRAGMA table_info(messages)")}
            q = "SELECT contact_email, date, subject, bounce_kind, bounce_detail FROM messages WHERE direction='bounce'"
            if "bounce_final" in cols:
                q += " AND COALESCE(bounce_final,1)=1"
            params: tuple = ()
            if since:
                q += " AND date>=?"
                params = (since,)
            for r in con.execute(q, params):
                if r["contact_email"]:
                    kind = r["bounce_kind"] or "other"
                    out.append(Event(r["contact_email"].lower(), "bounce", r["date"] or "", f"{kind}: {r['bounce_detail'] or r['subject'] or ''}"[:300]))
            q2 = "SELECT email, status, updated_at, last_reply_at FROM contacts WHERE status IN (%s)" % ",".join("?" * len(STOP_STATUSES))
            p2: list = list(STOP_STATUSES)
            if since:
                q2 += " AND COALESCE(updated_at,'')>=?"
                p2.append(since)
            for r in con.execute(q2, p2):
                if r["email"]:
                    kind = "bounce" if r["status"] == "bounced" else ("reply" if r["status"] in ("replied", "interested", "interviewing", "offer") else "status")
                    out.append(Event(r["email"].lower(), kind, r["updated_at"] or r["last_reply_at"] or "", f"tracker status={r['status']}"))
        except Exception as exc:
            log.warning("tracker events read failed: %s", exc)
        finally:
            con.close()
        return out
