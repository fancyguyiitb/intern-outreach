"""Snowball discovery from investor portfolio pages.

Starts from a seed list of seed-stage US/EU funds and accelerators whose portfolio pages are plain
HTML. Every fund linked from a startup's site ("backed by ...") or from another fund's portfolio is
added to the `frontier` table, so the set of portfolios keeps growing as the crawler runs.
"""
from __future__ import annotations

import asyncio
import logging
import re
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from ..config import settings
from ..http import Fetcher
from ..util import BIG_DOMAINS, detect_region, domain_of, is_media_domain, looks_like_fund

log = logging.getLogger("radar.portfolio")

# Verified 2026-12: these pages list their startups in static HTML.
SEED_PORTFOLIOS: list[str] = [
    "https://www.kimaventures.com/portfolio", "https://www.antler.co/portfolio", "https://seedcamp.com/companies/",
    "https://www.initialized.com/portfolio", "https://www.afore.vc/portfolio", "https://www.flybridge.com/portfolio",
    "https://www.capnamic.com/portfolio", "https://www.foundercollective.com/portfolio", "https://byfounders.vc/portfolio",
    "https://www.conceptventures.vc/portfolio", "https://boldstart.vc/portfolio", "https://www.techstars.com/portfolio",
    "https://www.daphni.com/portfolio", "https://www.elaia.com/portfolio", "https://www.liquid2.vc/portfolio",
]

PORTFOLIO_LINK_RE = re.compile(r"portfolio|companies|startups|investments|our-founders|backed|founders", re.I)
JUNK_TEXT = {"company website", "visit site", "go to website", "www", "homepage", "", "website", "visit", "visit website", "learn more", "read more", "view", "more", "link", "site", "→", "↗", "website ↗", "open", "details"}
NON_TARGET_TLDS = {"in", "au", "jp", "cn", "sg", "il", "kr", "br", "mx", "ng", "ke", "za", "ae", "tw", "hk", "nz", "tr", "pk", "vn", "ph", "th", "id", "ru", "ua", "ca"}
SKIP_DOMAINS = {"apple.com", "play.google.com", "apps.apple.com", "calendly.com", "typeform.com", "airtable.com", "google.com", "goo.gl", "forms.gle", "webflow.io", "webflow.com", "squarespace.com", "wix.com", "framer.com", "framer.website", "linktr.ee", "carrd.co", "hubspot.com", "mailchimp.com", "zendesk.com", "intercom.com", "cookiebot.com", "onetrust.com", "termly.io", "iubenda.com", "vimeo.com", "soundcloud.com", "anchor.fm", "apple.co", "spotify.link", "angellist.com", "angel.co", "signal.nfx.com", "f6s.com", "eventbrite.co.uk", "meetup.com", "luma.com"}


MONTHS = r"(January|February|March|April|May|June|July|August|September|October|November|December)"


def _clean(txt: str) -> str:
    txt = re.sub(r"\s+", " ", txt or "").strip()
    m = re.match(r"(?i)^(?:link to|visit|go to)\s+(.+?)(?:['’]s)?\s+(?:website|site|homepage)$", txt)
    if m:
        txt = m.group(1)
    txt = re.sub(r"\s*\(\d+\)|\.(png|jpe?g|svg|webp|gif)$", "", txt, flags=re.I)
    txt = re.sub(rf"\s+{MONTHS}\s+\d{{4}}$", "", txt)
    txt = re.sub(r"\s+\d{4}$", "", txt)
    words = txt.split()
    if words and all(len(w) == 1 for w in words) and len(words) > 3:
        return ""  # letter-spaced animation junk
    if "/" in txt or "_" in txt or re.search(r"\.(js|css|png|jpe?g|svg|webp|html?)\b", txt, re.I):
        return ""  # asset paths and file names leaking from img alt / data attributes
    return txt.strip(" -|·")


def _label_name(domain: str) -> str:
    label = domain.split(".")[0]
    label = re.sub(r"^(join|get|try|use|hello|meet|with|go)(?=[a-z]{3,})", "", label)
    label = re.sub(r"(?<=[a-z]{3})(hq|app)$", "", label)
    return label.replace("-", " ").title()


def _name_for(a, domain: str) -> str:
    txt = _clean(a.get_text(" ", strip=True))
    if txt.lower() in JUNK_TEXT or len(txt) > 40 or len(txt) < 2 or "http" in txt.lower() or "." + domain.rsplit(".", 1)[-1] in txt.lower():
        img = a.find("img")
        alt = (img.get("alt") or img.get("title") or "") if img else ""
        alt = _clean(re.sub(r"(?i)\b(logo|icon|image|img)\b", "", alt).strip(" -_|"))
        txt = alt if 2 <= len(alt) <= 40 and alt.lower() not in JUNK_TEXT else ""
    if not txt:
        txt = _label_name(domain)
    return txt


def extract(html: str, page_url: str) -> tuple[dict[str, str], set[str]]:
    """Return ({startup_domain: name}, {fund_domains}) from a portfolio page."""
    soup = BeautifulSoup(html, "lxml")
    fund_dom = domain_of(page_url) or ""
    companies: dict[str, str] = {}
    funds: set[str] = set()
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href.lower().startswith("http"):
            continue
        d = domain_of(href)
        if d and (d.split(".")[0] in {"careers", "jobs", "apply"} or any(x in d for x in ("welcomekit", "workable", "greenhouse", "lever.co", "ashbyhq", "teamtailor", "recruitee", "personio"))):
            continue
        if not d or d == fund_dom or d.endswith("." + fund_dom) or fund_dom.endswith("." + d):
            continue
        if is_media_domain(d) or d in SKIP_DOMAINS or d in BIG_DOMAINS:
            continue
        if looks_like_fund(d):
            funds.add(d)
            continue
        path = urlparse(href).path.strip("/")
        if path and (path.count("/") > 0 or len(path) > 6):
            continue  # deep link: article, not a company homepage
        if d.rsplit(".", 1)[-1] in NON_TARGET_TLDS or ".".join(d.split(".")[-2:]) in {"co.in", "com.au", "co.jp", "com.br", "co.za", "co.il", "com.sg"}:
            continue
        companies.setdefault(d, _name_for(a, d))
    if len(companies) < 8:  # not a portfolio grid
        return {}, funds
    return companies, funds


def find_portfolio_links(html: str, base_url: str) -> list[str]:
    soup = BeautifulSoup(html, "lxml")
    base_dom = domain_of(base_url)
    out = []
    for a in soup.find_all("a", href=True):
        u = urljoin(base_url, a["href"])
        if domain_of(u) != base_dom:
            continue
        if PORTFOLIO_LINK_RE.search(urlparse(u).path) or PORTFOLIO_LINK_RE.search(a.get_text(" ", strip=True) or ""):
            u = u.split("#")[0]
            if u not in out and u.rstrip("/") != base_url.rstrip("/"):
                out.append(u)
    return out[:3]


async def crawl_page(f: Fetcher, url: str, kind: str) -> tuple[str, dict[str, str], set[str]]:
    """Returns (page_used, companies, funds). For a fund homepage, hops to its portfolio page."""
    html = await f.get_text(url)
    if not html:
        return url, {}, set()
    companies, funds = extract(html, url)
    if companies or kind == "portfolio":
        if not companies and kind == "portfolio":
            # maybe the seed URL redirected to a landing page: try links once
            for link in find_portfolio_links(html, url):
                h2 = await f.get_text(link)
                if h2:
                    c2, f2 = extract(h2, link)
                    funds |= f2
                    if c2:
                        return link, c2, funds
        return url, companies, funds
    for link in find_portfolio_links(html, url):
        h2 = await f.get_text(link)
        if not h2:
            continue
        c2, f2 = extract(h2, link)
        funds |= f2
        if c2:
            return link, c2, funds
    return url, {}, funds


async def discover(f: Fetcher, db) -> list[dict]:
    db.seed_frontier(SEED_PORTFOLIOS, "portfolio")
    due = db.frontier_due(limit=settings.portfolio_pages_per_round, recrawl_days=7)
    sem = asyncio.Semaphore(16)
    out: list[dict] = []
    new_funds = 0

    async def one(row):
        nonlocal new_funds
        async with sem:
            try:
                page, companies, funds = await crawl_page(f, row["url"], row["kind"])
            except Exception as e:
                log.debug("portfolio %s failed: %r", row["url"], e)
                page, companies, funds = row["url"], {}, set()
        for fd in funds:
            new_funds += db.add_frontier(f"https://{fd}", "fund_home", page)
        fund = domain_of(page)
        for d, name in companies.items():
            region = detect_region(None, d)
            if region and region not in settings.regions:
                continue
            out.append({
                "name": name, "domain": d, "website": f"https://{d}", "region": region,
                "source": "portfolio", "source_ref": page, "article_url": page,
                "funding_round": f"Backed by {fund}",
            })
        db.mark_frontier(row["url"], len(companies), "ok" if companies else "empty")

    await asyncio.gather(*[one(r) for r in due])
    log.info("portfolio: crawled %d fund pages, %d startups, +%d funds queued", len(due), len(out), new_funds)
    return out
