"""Public job-board APIs (no auth). Shapes checked live on 2026-12-11; fixtures in tests/fixtures/ats/.

greenhouse: GET https://boards-api.greenhouse.io/v1/boards/{slug}/jobs            -> {"jobs":[{id,title,location{name},absolute_url,updated_at,...}]}
            (content=true adds full descriptions but Stripe's board is 5.7 MB; we fetch per job on demand:
             GET https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{id} -> {content, ...})
lever:      GET https://api.lever.co/v0/postings/{slug}?mode=json               -> [{text,categories{location,team,commitment},hostedUrl,createdAt(ms),descriptionPlain,workplaceType}]
ashby:      GET https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=false -> {"jobs":[{title,location,jobUrl,publishedAt,isRemote,employmentType,descriptionPlain,isListed}]}
workable:   GET https://apply.workable.com/api/v1/widget/accounts/{slug}        -> {"name","description","jobs":[...]}
            Every account tried returned jobs=[] (the widget feed looks switched off), so Workable boards
            fall back to the HTML extractor; the client is kept for when it answers again."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone

from ..net.denylist import DeniedURL
from ..net.fetcher import FetchError, Fetcher

log = logging.getLogger("enricher.ats")

_INTERN = ("intern", "internship", "trainee", "apprentice", "graduate", "fresher", "campus")


@dataclass
class Opening:
    title: str
    url: str
    location: str | None = None
    posted_at: str | None = None
    is_remote: bool | None = None
    is_internship: bool = False
    description: str | None = None
    source: str = ""
    skills: list[str] = field(default_factory=list)


def looks_internship(title: str, extra: str = "") -> bool:
    t = f"{title} {extra}".lower()
    return any(k in t for k in _INTERN)


def _remote(location: str | None, flag=None) -> bool | None:
    if flag is not None:
        return bool(flag)
    if location and "remote" in location.lower():
        return True
    return None


def _ms_to_iso(ms) -> str | None:
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).date().isoformat()
    except (TypeError, ValueError, OSError):
        return None


async def greenhouse(f: Fetcher, slug: str) -> list[Opening] | None:
    url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"
    data = await _get(f, url)
    if data is None:
        return None
    out = []
    for j in data.get("jobs", []):
        loc = (j.get("location") or {}).get("name")
        out.append(Opening(title=j.get("title") or "", url=j.get("absolute_url") or "", location=loc,
                           posted_at=(j.get("first_published") or j.get("updated_at") or "")[:10] or None,
                           is_remote=_remote(loc), is_internship=looks_internship(j.get("title") or ""), source="ats:greenhouse"))
    return out


async def greenhouse_job_text(f: Fetcher, slug: str, job_url: str) -> str | None:
    import re
    from html import unescape

    m = re.search(r"gh_jid=(\d+)|/jobs/(\d+)", job_url)
    jid = next((g for g in m.groups() if g), None) if m else None
    if not jid:
        return None
    data = await _get(f, f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{jid}")
    if not data:
        return None
    html = unescape(data.get("content") or "")
    return re.sub(r"<[^>]+>", " ", html)


async def lever(f: Fetcher, slug: str) -> list[Opening] | None:
    data = await _get(f, f"https://api.lever.co/v0/postings/{slug}?mode=json")
    if data is None:
        return None
    out = []
    for j in data if isinstance(data, list) else []:
        cats = j.get("categories") or {}
        loc = cats.get("location") or ", ".join(cats.get("allLocations") or []) or None
        wt = (j.get("workplaceType") or "").lower()
        out.append(Opening(title=j.get("text") or "", url=j.get("hostedUrl") or j.get("applyUrl") or "", location=loc,
                           posted_at=_ms_to_iso(j.get("createdAt")), is_remote=True if wt == "remote" else _remote(loc),
                           is_internship=looks_internship(j.get("text") or "", cats.get("commitment") or ""),
                           description=(j.get("descriptionPlain") or "")[:4000] or None, source="ats:lever"))
    return out


async def ashby(f: Fetcher, slug: str) -> list[Opening] | None:
    data = await _get(f, f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=false")
    if data is None:
        return None
    out = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        out.append(Opening(title=j.get("title") or "", url=j.get("jobUrl") or j.get("applyUrl") or "", location=j.get("location"),
                           posted_at=(j.get("publishedAt") or "")[:10] or None, is_remote=_remote(j.get("location"), j.get("isRemote")),
                           is_internship=looks_internship(j.get("title") or "", j.get("employmentType") or ""),
                           description=(j.get("descriptionPlain") or "")[:4000] or None, source="ats:ashby"))
    return out


async def workable(f: Fetcher, slug: str) -> list[Opening] | None:
    data = await _get(f, f"https://apply.workable.com/api/v1/widget/accounts/{slug}")
    if not data or not data.get("jobs"):
        return None  # empty feed -> let the HTML extractor try the public page
    out = []
    for j in data.get("jobs", []):
        loc = j.get("city") or j.get("location") or j.get("country")
        out.append(Opening(title=j.get("title") or "", url=j.get("url") or j.get("shortlink") or "", location=loc if isinstance(loc, str) else None,
                           posted_at=(j.get("published_on") or j.get("published") or "")[:10] or None,
                           is_remote=_remote(loc if isinstance(loc, str) else None, j.get("telecommuting")),
                           is_internship=looks_internship(j.get("title") or "", j.get("employment_type") or ""), source="ats:workable"))
    return out


CLIENTS = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby, "workable": workable}


async def fetch_openings(f: Fetcher, ats: str, slug: str) -> list[Opening] | None:
    fn = CLIENTS.get(ats)
    if fn is None:
        return None
    return await fn(f, slug)


async def _get(f: Fetcher, url: str):
    try:
        return await f.get_json(url, robots=False, use_cache=False)
    except (FetchError, DeniedURL) as exc:
        log.debug("ats %s: %s", url, exc)
        return None
