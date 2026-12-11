"""Which careers system is behind a URL? Patterns from PLAN §5 plus arachnode ats_detector.py (grnh.se, Workday)."""
from __future__ import annotations

import re
from urllib.parse import urlparse

_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("greenhouse", re.compile(r"(?:boards|job-boards)\.greenhouse\.io/([A-Za-z0-9_\-]+)")),
    ("greenhouse", re.compile(r"boards\.eu\.greenhouse\.io/([A-Za-z0-9_\-]+)")),
    ("lever", re.compile(r"jobs\.(?:eu\.)?lever\.co/([A-Za-z0-9_\-]+)")),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_\-\.]+)")),
    ("workable", re.compile(r"(?:apply|jobs)\.workable\.com/([A-Za-z0-9_\-]+)")),
    ("workday", re.compile(r"([A-Za-z0-9\-]+)\.(?:wd\d+\.)?myworkdayjobs\.com")),
    ("keka", re.compile(r"([A-Za-z0-9\-]+)\.keka\.com/careers")),
    ("zohorecruit", re.compile(r"([A-Za-z0-9\-]+)\.zohorecruit\.(?:com|in)")),
    ("darwinbox", re.compile(r"([A-Za-z0-9\-]+)\.darwinbox\.(?:in|com)")),
    ("freshteam", re.compile(r"([A-Za-z0-9\-]+)\.freshteam\.com")),
    ("smartrecruiters", re.compile(r"(?:careers|jobs)\.smartrecruiters\.com/([A-Za-z0-9_\-]+)")),
    ("recruitee", re.compile(r"([A-Za-z0-9\-]+)\.recruitee\.com")),
    ("bamboohr", re.compile(r"([A-Za-z0-9\-]+)\.bamboohr\.com/(?:careers|jobs)")),
    ("rippling", re.compile(r"ats\.rippling\.com/([A-Za-z0-9_\-]+)")),
    ("jobvite", re.compile(r"jobs\.jobvite\.com/([A-Za-z0-9_\-]+)")),
    ("notion", re.compile(r"([A-Za-z0-9\-]+)\.notion\.site")),
    ("wellfound", re.compile(r"wellfound\.com/company/([A-Za-z0-9_\-]+)")),  # deny-listed: detected, never fetched
]
API_ATS = {"greenhouse", "lever", "ashby", "workable"}
SHORTLINKS = ("grnh.se",)


def detect(url: str) -> tuple[str, str] | None:
    """(ats, slug) or None."""
    for ats, rx in _PATTERNS:
        m = rx.search(url or "")
        if m:
            slug = m.group(1)
            if ats in ("greenhouse", "lever", "ashby", "workable") and slug.lower() in ("embed", "jobs", "api", "job", "careers"):
                continue
            return ats, slug
    return None


def is_shortlink(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    return any(host == s or host.endswith("." + s) for s in SHORTLINKS)


def find_in_links(urls: list[str]) -> tuple[str, str, str] | None:
    """First (ats, slug, url) among the given links, preferring API-backed systems."""
    found: list[tuple[str, str, str]] = []
    for u in urls:
        d = detect(u)
        if d:
            found.append((d[0], d[1], u))
    if not found:
        return None
    found.sort(key=lambda t: (0 if t[0] in API_ATS else 1))
    return found[0]
