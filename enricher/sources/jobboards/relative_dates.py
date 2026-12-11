"""'today' / '3 days ago' / '2 weeks ago' -> ISO date. From arachnode scrapers/internshala.py (MIT)."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
_REL = re.compile(r"(\d+)\+?\s*(minute|min|hour|hr|day|week|month)s?\s*ago", re.I)
_FEW = re.compile(r"few\s+(hours|days)\s+ago", re.I)


def parse_relative(text: str | None, now: datetime | None = None) -> str | None:
    if not text:
        return None
    t = text.strip().lower()
    now = now or datetime.now(IST)
    if "just now" in t or "today" in t or "posted today" in t:
        return now.date().isoformat()
    if "yesterday" in t:
        return (now - timedelta(days=1)).date().isoformat()
    m = _FEW.search(t)
    if m:
        return (now - timedelta(days=1 if m.group(1) == "days" else 0)).date().isoformat()
    m = _REL.search(t)
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2)
    if unit.startswith(("minute", "min", "hour", "hr")):
        dt = now - timedelta(hours=n if unit.startswith(("hour", "hr")) else 0)
    elif unit == "day":
        dt = now - timedelta(days=n)
    elif unit == "week":
        dt = now - timedelta(weeks=n)
    else:
        dt = now - timedelta(days=30 * n)
    return dt.date().isoformat()
