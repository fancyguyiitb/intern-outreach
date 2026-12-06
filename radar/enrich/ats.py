"""Pull job postings from common startup ATS boards and flag internships."""
from __future__ import annotations

import logging
import re

from ..http import Fetcher

log = logging.getLogger("radar.ats")
INTERN_RE = re.compile(r"\bintern(ship)?s?\b|\bco-?op\b|\bworking student\b|\bwerkstudent\b|\bnew grad\b|\bgraduate\b|\bapprentice", re.I)


def _remote(location: str | None, flag) -> str | None:
    """Boards flag remote roles separately from the location text; fold the flag into the text."""
    if flag and "remote" not in (location or "").lower():
        return f"{location} (Remote)" if location else "Remote"
    return location


def _kind(url: str) -> tuple[str, str] | None:
    m = re.search(r"(?:boards|job-boards)\.greenhouse\.io/([\w\-]+)", url)
    if m: return "greenhouse", m.group(1)
    m = re.search(r"jobs\.lever\.co/([\w\-]+)", url)
    if m: return "lever", m.group(1)
    m = re.search(r"jobs\.ashbyhq\.com/([\w\-\.]+)", url)
    if m: return "ashby", m.group(1)
    m = re.search(r"(?:apply|jobs)\.workable\.com/([\w\-]+)", url)
    if m: return "workable", m.group(1)
    m = re.search(r"https?://([\w\-]+)\.recruitee\.com", url)
    if m: return "recruitee", m.group(1)
    m = re.search(r"workatastartup\.com/companies/([\w\-]+)", url)
    if m: return "workatastartup", m.group(1)
    return None


async def jobs_for(f: Fetcher, ats_urls: list[str], slug_guess: str | None = None) -> tuple[str | None, list[dict]]:
    urls = list(ats_urls)
    if not urls and slug_guess:
        slug = re.sub(r"[^a-z0-9\-]", "", slug_guess.lower())
        if len(slug) >= 3:
            urls = [f"https://boards.greenhouse.io/{slug}", f"https://jobs.lever.co/{slug}", f"https://jobs.ashbyhq.com/{slug}"]
    for u in urls:
        k = _kind(u)
        if not k:
            continue
        kind, token = k
        jobs: list[dict] = []
        d = None
        try:
            if kind == "greenhouse":
                d = await f.get_json(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs", polite=False, robots=False)
                for j in (d or {}).get("jobs", []):
                    jobs.append({"title": j.get("title"), "url": j.get("absolute_url"), "location": (j.get("location") or {}).get("name"), "posted_at": (j.get("updated_at") or "")[:10]})
            elif kind == "lever":
                d = await f.get_json(f"https://api.lever.co/v0/postings/{token}?mode=json", polite=False, robots=False)
                for j in d or []:
                    jobs.append({"title": j.get("text"), "url": j.get("hostedUrl"), "location": _remote(( j.get("categories") or {}).get("location"), j.get("workplaceType") == "remote"), "posted_at": None})
            elif kind == "ashby":
                d = await f.get_json(f"https://api.ashbyhq.com/posting-api/job-board/{token}?includeCompensation=false", polite=False, robots=False)
                for j in (d or {}).get("jobs", []):
                    jobs.append({"title": j.get("title"), "url": j.get("jobUrl"), "location": _remote(j.get("location"), j.get("isRemote") or j.get("workplaceType") == "Remote"), "posted_at": (j.get("publishedAt") or "")[:10]})
            elif kind == "workable":
                d = await f.get_json(f"https://apply.workable.com/api/v1/widget/accounts/{token}", polite=False, robots=False)
                for j in (d or {}).get("jobs", []):
                    jobs.append({"title": j.get("title"), "url": j.get("url") or j.get("shortlink"), "location": _remote(", ".join(x for x in (j.get("city"), j.get("country")) if x), j.get("telecommuting")), "posted_at": (j.get("published_on") or "")[:10]})
            elif kind == "recruitee":
                d = await f.get_json(f"https://{token}.recruitee.com/api/offers/", polite=False, robots=False)
                for j in (d or {}).get("offers", []):
                    jobs.append({"title": j.get("title"), "url": j.get("careers_url"), "location": j.get("location"), "posted_at": (j.get("published_at") or "")[:10]})
            else:
                continue
        except Exception as e:
            log.debug("ATS %s/%s failed: %s", kind, token, e)
            continue
        if d is None:
            continue  # board does not exist (slug guess missed)
        for j in jobs:
            j["is_intern"] = bool(INTERN_RE.search(j.get("title") or ""))
        return f"{kind}:{token}", jobs
    return None, []
