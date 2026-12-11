"""Naukri public search pages, rendered with Playwright (checked live 2026-12-11: plain HTTP returns a
Next.js shell with no job cards, so arachnode's httpx version cannot work any more).

URL: https://www.naukri.com/{role-slug}-jobs   (page 1 only: deeper pages need '?pageNo=' which the
deny-list's `restricted` rules refuse, and robots.txt is silent on them; one page per role is enough).
Never calls naukri.com/jobapi (that needs their app's private headers).
Selectors start from arachnode scraper-service/scrapers/naukri.py (MIT) and must be re-verified against
tests/fixtures/naukri_listing.html when they stop matching."""
from __future__ import annotations

import logging
from urllib.parse import urljoin

from selectolax.lexbor import LexborHTMLParser

from ...net.denylist import DeniedURL
from ...net.fetcher import FetchBlocked, RobotsDisallowed
from .. import DiscoveredCompany
from .base import BoardBudget, Listing, log
from .relative_dates import parse_relative

BASE = "https://www.naukri.com"
HOST = "naukri.com"

SELECTORS = {
    "card": "div.srp-jobtuple-wrapper, div.srp-jobtuple-root, article.jobTuple, div.cust-job-tuple",
    "title": "a.title, a.jobTitle, h2 a",
    "company": "a.comp-name, span.comp-name, a.subTitle, span.comp-dtls-wrap a",
    "location": "span.loc-wrap span.locWdth, span.locWdth, span.loc span a, li.location span, span.location",
    "skills": "ul.tags-gt li, ul.tags li, li.tag-li, span.tag-li",
    "posted": "span.job-post-day, span.jobPostDay, span[title*='Posted']",
    "experience": "span.expwdth, span.exp-wrap span, li.experience span",
}


def parse_listing(html: str, page_url: str) -> list[Listing]:
    tree = LexborHTMLParser(html)
    out: list[Listing] = []
    for card in tree.css(SELECTORS["card"]):
        t = card.css_first(SELECTORS["title"])
        c = card.css_first(SELECTORS["company"])
        if not t or not c:
            continue
        title, company = t.text(strip=True), c.text(strip=True)
        href = t.attributes.get("href") or ""
        url = urljoin(BASE + "/", href) if href else page_url
        loc = card.css_first(SELECTORS["location"])
        skills = [n.text(strip=True) for n in card.css(SELECTORS["skills"])]
        p = card.css_first(SELECTORS["posted"])
        exp = card.css_first(SELECTORS["experience"])
        exp_text = exp.text(strip=True).lower() if exp else ""
        if not title or not company:
            continue
        out.append(Listing(company=company, title=title, url=url, location=loc.text(strip=True) if loc else None,
                           skills=[s for s in skills if s][:12], stipend=None, posted_at=parse_relative(p.text(strip=True)) if p else None,
                           is_internship="intern" in title.lower() or exp_text.startswith("0")))
    return out


async def discover(ctx) -> list[DiscoveredCompany]:
    cfg = ctx.settings.jobboards
    budget = BoardBudget(ctx, "naukri", HOST)
    out: list[DiscoveredCompany] = []
    seen: set[str] = set()
    for slug in ctx.profile.board_role_slugs():
        if not await budget.can_request():
            log.info("naukri: daily request budget used or paused; stopping")
            break
        url = f"{BASE}/{slug}-jobs"
        try:
            html = await ctx.renderer.render(url, wait_selector=SELECTORS["card"].split(",")[0], rate_key=HOST,
                                             min_interval=cfg.per_request_interval_s)
        except FetchBlocked as exc:
            await budget.pause(str(exc))
            break
        except (RobotsDisallowed, DeniedURL) as exc:
            log.warning("naukri: %s", exc)
            break
        except Exception as exc:  # browser trouble: not a block, just skip this role
            log.warning("naukri render %s: %s", url, exc)
            continue
        listings = parse_listing(html, url)
        log.info("naukri %s: %d cards", slug, len(listings))
        if not listings and "captcha" in html.lower():
            await budget.pause("captcha page")
            break
        for li in listings:
            if li.url in seen:
                continue
            seen.add(li.url)
            out.append(DiscoveredCompany(
                name=li.company, source="naukri", source_url=url,
                opening={"title": li.title, "location": li.location, "url": li.url, "skills": li.skills, "stipend": None,
                         "posted_at": li.posted_at, "is_internship": li.is_internship, "source": "naukri"},
                notes={"one_line": f"Hiring: {li.title}" + (f" ({li.location})" if li.location else "")},
            ))
    return out
