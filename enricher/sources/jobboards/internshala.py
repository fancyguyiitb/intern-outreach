"""Internshala public listing pages (server-rendered; plain HTTP works. Checked live 2026-12-11).

URLs:  https://internshala.com/internships/{role-slug}-internship/            page N: .../page-N/
       https://internshala.com/jobs/{role-slug}-jobs/                          page N: .../page-N/
robots.txt disallows /internship/details/, /job/details/, /*/search/, /api/ and any '?' URL; the
deny-list's `restricted` rules only let these listing paths through.
Selectors ported from arachnode scraper-service/scrapers/internshala.py (MIT, (c) 2026 Vaibhav Sharma)."""
from __future__ import annotations

import logging
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from ...net.denylist import DeniedURL
from ...net.fetcher import FetchBlocked, FetchError, RobotsDisallowed
from .. import DiscoveredCompany
from .base import BoardBudget, Listing, log
from .relative_dates import parse_relative

BASE = "https://internshala.com"
HOST = "internshala.com"

# Update these when Internshala changes its markup; each entry is a list of fallbacks.
SELECTORS = {
    "card": "div.individual_internship",
    "title": "h3.job-internship-name a, h3.job-internship-name, a.job-title-href, div.profile h3 a, h2.job-internship-name a",
    "company": "p.company-name, h4.company-name a, div.company_name a, div.company_and_premium p.company-name",
    "location": "p.locations span a, p.locations span, a.location_link, div.locations span",
    "skills": "div.job_skills div.job_skill, div.round_tabs_container span.round_tabs, span.round_tabs",
    "stipend": "span.stipend, div.stipend_container span.stipend, div.detail-row-1 div.row-1-item span.desktop",
    "posted": "div.status-info span, div.status-inactive span, div.status-success span, div.posted_recently, div.status-small span",
}


def parse_listing(html: str, page_url: str) -> list[Listing]:
    tree = LexborHTMLParser(html)
    out: list[Listing] = []
    for card in tree.css(SELECTORS["card"]):
        title_el = card.css_first(SELECTORS["title"])
        comp_el = card.css_first(SELECTORS["company"])
        if not title_el or not comp_el:
            continue
        title = title_el.text(strip=True)
        company = comp_el.text(strip=True)
        href = title_el.attributes.get("href") or card.attributes.get("data-href") or ""
        if not href:
            a = card.css_first("a[href*='/internship/detail'], a[href*='/job/detail']")
            href = a.attributes.get("href", "") if a else ""
        url = urljoin(BASE + "/", href) if href else page_url
        loc_el = card.css_first(SELECTORS["location"])
        location = loc_el.text(strip=True) if loc_el else None
        skills = [n.text(strip=True) for n in card.css(SELECTORS["skills"])]
        skills = [s for s in skills if s and len(s) < 40][:12]
        st_el = card.css_first(SELECTORS["stipend"])
        stipend = st_el.text(strip=True) if st_el else None
        posted = None
        p_el = card.css_first(SELECTORS["posted"])
        posted = parse_relative(p_el.text(strip=True)) if p_el else None
        if posted is None:
            posted = parse_relative(card.text(separator=" ", strip=True)[-400:])
        if not company or not title:
            continue
        out.append(Listing(company=company, title=title, url=url, location=location, skills=skills, stipend=stipend,
                           posted_at=posted, is_internship="/internship" in url or "intern" in title.lower() or "/internships/" in page_url))
    return out


def page_url(kind: str, slug: str, page: int) -> str:
    base = f"{BASE}/internships/{slug}-internship/" if kind == "internships" else f"{BASE}/jobs/{slug}-jobs/"
    return base if page == 1 else f"{base}page-{page}/"


async def discover(ctx) -> list[DiscoveredCompany]:
    cfg = ctx.settings.jobboards
    budget = BoardBudget(ctx, "internshala", HOST)
    out: list[DiscoveredCompany] = []
    seen_urls: set[str] = set()
    kinds = ["internships"] + (["jobs"] if "internship" not in ctx.profile.employment or len(ctx.profile.employment) > 1 else [])
    for slug in ctx.profile.board_role_slugs():
        for kind in kinds:
            seen_final: set[str] = set()
            for page in range(1, cfg.max_pages_per_role + 1):
                if not await budget.can_request():
                    log.info("internshala: daily request budget used or paused; stopping")
                    return out
                url = page_url(kind, slug, page)
                try:
                    r = await ctx.fetcher.get(url, kind="html", rate_key=HOST, min_interval=cfg.per_request_interval_s, use_cache=False)
                except FetchBlocked as exc:
                    await budget.pause(str(exc))
                    return out
                except (RobotsDisallowed, DeniedURL) as exc:
                    log.warning("internshala: %s", exc)
                    return out
                except FetchError as exc:
                    log.warning("internshala %s: %s", url, exc)
                    break
                if not r.ok:
                    break
                if r.final_url.rstrip("/") in seen_final:  # past the last page: Internshala redirects to page 1
                    break
                seen_final.add(r.final_url.rstrip("/"))
                listings = parse_listing(r.text, url)
                log.info("internshala %s/%s page %d: %d cards", kind, slug, page, len(listings))
                if not listings:
                    break
                for li in listings:
                    if li.url in seen_urls:
                        continue
                    seen_urls.add(li.url)
                    out.append(DiscoveredCompany(
                        name=li.company, source="internshala", source_url=url,
                        opening={"title": li.title, "location": li.location, "url": li.url, "skills": li.skills, "stipend": li.stipend,
                                 "posted_at": li.posted_at, "is_internship": li.is_internship, "source": "internshala"},
                        notes={"one_line": f"Hiring: {li.title}" + (f" ({li.location})" if li.location else "")},
                    ))
    return out
