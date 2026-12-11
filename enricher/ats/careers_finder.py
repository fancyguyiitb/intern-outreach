"""Find a company's careers page and (if any) its ATS from the homepage, common paths and sitemap.xml."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

from ..extract.text import links, same_site
from ..net.denylist import DeniedURL
from ..net.fetcher import FetchError, Fetcher
from .detect import API_ATS, detect, find_in_links, is_shortlink

log = logging.getLogger("enricher.careers")

_CAREER_WORDS = re.compile(r"career|jobs?\b|join[- ]?us|join[- ]the[- ]team|hiring|openings|open[- ]roles|positions|vacanc|work[- ]with[- ]us|life[- ]at|opportunit", re.I)
COMMON_PATHS = ("/careers", "/careers/", "/jobs", "/join-us", "/join", "/work-with-us", "/openings", "/hiring", "/career", "/jobs/")


@dataclass
class CareersInfo:
    homepage_html: str | None = None
    careers_url: str | None = None
    careers_html: str | None = None
    ats: str | None = None
    ats_slug: str | None = None
    ats_url: str | None = None
    extra_pages: dict[str, str] = field(default_factory=dict)   # url -> html for about/team pages fetched on the way


def _candidate_links(html: str, base: str, domain: str) -> list[str]:
    out = []
    for href, text in links(html, base):
        if detect(href) or is_shortlink(href):
            out.append(href)
            continue
        if same_site(href, domain) and (_CAREER_WORDS.search(href.split(domain, 1)[-1]) or _CAREER_WORDS.search(text or "")):
            out.append(href)
    return out


async def find(f: Fetcher, domain: str, website: str | None = None) -> CareersInfo:
    info = CareersInfo()
    base = website or f"https://{domain}/"
    home = await f.get_text(base)
    if home is None and website:
        home = await f.get_text(f"https://{domain}/")
    info.homepage_html = home
    cands: list[str] = []
    if home:
        cands = _candidate_links(home, base, domain)
        hit = find_in_links(cands)
        if hit:
            info.ats, info.ats_slug, info.ats_url = hit
            info.careers_url = hit[2]
    # follow short links / resolve redirects to an ATS
    for u in cands[:6]:
        if info.ats:
            break
        if is_shortlink(u):
            try:
                r = await f.get(u, kind="html", robots=False)
                d = detect(r.final_url)
                if d:
                    info.ats, info.ats_slug, info.ats_url, info.careers_url = d[0], d[1], r.final_url, r.final_url
            except (FetchError, DeniedURL):
                continue
    # careers page on the company's own site
    page_cands = [u for u in cands if same_site(u, domain)] + [f"https://{domain}{p}" for p in COMMON_PATHS]
    seen: set[str] = set()
    for u in page_cands:
        key = u.rstrip("/").lower()
        if key in seen:
            continue
        seen.add(key)
        try:
            r = await f.get(u, kind="html")
        except (FetchError, DeniedURL):
            continue
        if not r.ok or len(r.body) < 500:
            continue
        info.careers_url = info.careers_url or r.final_url
        info.careers_html = r.text
        d = detect(r.final_url)
        if d and not info.ats:
            info.ats, info.ats_slug, info.ats_url = d[0], d[1], r.final_url
        if not info.ats:
            hit = find_in_links([h for h, _ in links(r.text, r.final_url)])
            if hit:
                info.ats, info.ats_slug, info.ats_url = hit
        break
    if not info.careers_url:
        await _sitemap(f, domain, info)
    return info


async def _sitemap(f: Fetcher, domain: str, info: CareersInfo) -> None:
    for sm in (f"https://{domain}/sitemap.xml", f"https://{domain}/sitemap_index.xml"):
        try:
            r = await f.get(sm, kind="xml", max_bytes=2_000_000)
        except (FetchError, DeniedURL):
            continue
        if not r.ok:
            continue
        urls = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", r.text)[:2000]
        for u in urls:
            if _CAREER_WORDS.search(urlparse(u).path) and same_site(u, domain):
                try:
                    page = await f.get(u, kind="html")
                except (FetchError, DeniedURL):
                    continue
                if page.ok and len(page.body) > 500:
                    info.careers_url, info.careers_html = page.final_url, page.text
                    hit = find_in_links([h for h, _ in links(page.text, page.final_url)])
                    if hit:
                        info.ats, info.ats_slug, info.ats_url = hit
                    return
        return
