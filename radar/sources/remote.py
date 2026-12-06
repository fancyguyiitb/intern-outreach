"""Remote tech internships, collected on purpose rather than as a side effect of crawling startups.

simplify   the SimplifyJobs internship list (GitHub, community maintained, tech roles only): active roles
           whose location is remote. Most are limited to one country ("Remote in USA").
himalayas  remote-only job board, public API: internships open to anyone or to REMOTE_HOME_COUNTRY. Himalayas
           pages sit behind a bot check, so each role is matched to the same role on the company's own
           Greenhouse / Lever / Ashby board; matched ones can be filled by the applier, the rest stay in the
           sheet with the Himalayas link for applying by hand.

Each company comes back with its postings inline ("jobs"), saved by pipeline._save.
"""
from __future__ import annotations

import asyncio
import difflib
import logging
import re
import time
from datetime import date, datetime, timezone

from ..config import settings
from ..enrich.ats import jobs_for
from ..http import Fetcher
from ..roles import is_internship, is_tech, remote_scope
from ..util import detect_region

log = logging.getLogger("radar.remote")

SIMPLIFY = "https://raw.githubusercontent.com/SimplifyJobs/Summer{year}-Internships/dev/.github/scripts/listings.json"
HIMALAYAS = "https://himalayas.app/jobs/api/search?q={q}&page={page}"
UNPAID = re.compile(r"volunteer|unpaid|no stipend", re.I)
_last_fetch: dict[str, float] = {}  # source -> time of last pull, so hourly crawl rounds do not refetch 13 MB


def _due(name: str) -> bool:
    last = _last_fetch.get(name, 0)
    if time.time() - last < settings.remote_refresh_hours * 3600:
        return False
    _last_fetch[name] = time.time()
    return True


def _day(epoch) -> str | None:
    try:
        return datetime.fromtimestamp(int(epoch), tz=timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError):
        return None


def _company(name: str, location: str, source: str, ref: str, jobs: list[dict], **extra) -> dict:
    return {
        "name": name, "region": detect_region(location) or "REMOTE", "location": location, "source": source,
        "source_ref": ref, "article_url": ref, "has_internship": True, "jobs": jobs, **extra,
    }


async def simplify(f: Fetcher) -> list[dict]:
    if not _due("simplify"):
        return []
    y = date.today().year
    data = None
    for year in (y + 1, y):  # the list is renamed each season (Summer2027-Internships, Summer2028-...)
        data = await f.get_json(SIMPLIFY.format(year=year), polite=False, robots=False, max_bytes=60_000_000)
        if data:
            break
    if not data:
        log.warning("Simplify list unavailable")
        return []
    out: dict[str, dict] = {}
    for x in data:
        if not x.get("active") or not x.get("is_visible", True) or not x.get("url"):
            continue
        loc = "; ".join(x.get("locations") or [])
        scope = remote_scope(loc, x.get("title"))
        if not scope or not is_tech(x.get("title"), x.get("category")):
            continue
        if re.search(r"citizenship is required", x.get("sponsorship") or "", re.I) or UNPAID.search(x.get("title") or ""):
            continue
        job = {"title": x["title"], "url": x["url"], "location": loc, "is_intern": 1, "posted_at": _day(x.get("date_posted"))}
        name = x.get("company_name") or ""
        c = out.get(name.lower())
        if c:
            c["jobs"].append(job)
        else:
            out[name.lower()] = _company(name, loc, "simplify", f"https://simplify.jobs/p/{x.get('id')}", [job])
    log.info("Simplify: %d remote tech internships at %d companies", sum(len(c["jobs"]) for c in out.values()), len(out))
    return list(out.values())


def _norm_title(t: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]", " ", (t or "").lower())).strip()


async def _match_on_board(f: Fetcher, company: str, slug: str, title: str) -> tuple[str | None, dict | None]:
    """Find the same internship on the company's own ATS board."""
    cands = [slug, re.sub(r"[^a-z0-9]", "", company.lower()), re.sub(r"[^a-z0-9]+", "-", company.lower()).strip("-")]
    for cand in dict.fromkeys(c for c in cands if c):
        ats, jobs = await jobs_for(f, [], slug_guess=cand)
        if not ats:
            continue
        want = _norm_title(title)
        best, score = None, 0.0
        for j in jobs:
            if not j.get("is_intern") and not is_internship(j.get("title")):
                continue
            s = difflib.SequenceMatcher(None, want, _norm_title(j.get("title"))).ratio()
            if s > score:
                best, score = j, s
        return ats, (best if score >= 0.72 else None)
    return None, None


async def himalayas(f: Fetcher) -> list[dict]:
    if not _due("himalayas"):
        return []
    home = settings.remote_home.lower()
    seen, picked = set(), []
    for page in range(1, settings.himalayas_pages + 1):
        d = await f.get_json(HIMALAYAS.format(q="intern", page=page), polite=True, robots=False)
        jobs = (d or {}).get("jobs") or []
        if not jobs:
            break
        for j in jobs:
            key = j.get("guid")
            if not key or key in seen:
                continue
            seen.add(key)
            title = j.get("title") or ""
            if j.get("employmentType") != "Intern" and not is_internship(title):
                continue
            # title only: Himalayas category tags are loose ("India Intern" at a consultancy is tagged Developer)
            if not is_tech(title) or UNPAID.search(title + " " + (j.get("excerpt") or "")):
                continue
            where = j.get("locationRestrictions") or []
            if where and home not in " ".join(where).lower():
                continue  # remote, but only for residents of other countries
            picked.append(j)
    sem = asyncio.Semaphore(6)

    async def one(j: dict) -> dict:
        where = j.get("locationRestrictions") or []
        loc = "Remote - " + (", ".join(where) if where else "Anywhere")
        async with sem:
            ats, hit = await _match_on_board(f, j.get("companyName") or "", j.get("companySlug") or "", j.get("title") or "")
        url = hit["url"] if hit else j["guid"]
        job = {"title": j["title"], "url": url, "location": loc, "is_intern": 1, "posted_at": _day(j.get("pubDate"))}
        extra = {"ats": ats} if ats else {}
        return _company(j.get("companyName") or "", loc, "himalayas", j["guid"], [job], **extra)

    out = await asyncio.gather(*[one(j) for j in picked])
    matched = sum(1 for c in out if "himalayas.app" not in c["jobs"][0]["url"])
    log.info("Himalayas: %d remote tech internships open to %s or anyone; %d matched to a fillable job board",
             len(out), settings.remote_home, matched)
    return out


async def discover(f: Fetcher) -> list[dict]:
    parts = await asyncio.gather(simplify(f), himalayas(f), return_exceptions=True)
    out = []
    for p in parts:
        if isinstance(p, Exception):
            log.error("remote source failed: %r", p)
        else:
            out.extend(p)
    return out
