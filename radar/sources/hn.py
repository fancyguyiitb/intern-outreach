"""Hacker News 'Who is hiring?' threads via the Algolia API. Posts often carry emails directly."""
from __future__ import annotations

import html
import logging
import re

from bs4 import BeautifulSoup

from ..config import settings
from ..http import Fetcher
from ..util import EMAIL_RE, clean_emails, detect_region, domain_of, is_media_domain, normalize_company_name

log = logging.getLogger("radar.hn")
SEARCH = "https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&query=hiring&hitsPerPage=24"
ITEM = "https://hn.algolia.com/api/v1/items/{id}"

INTERN_RE = re.compile(r"\bintern(ship)?s?\b|\bco-?op\b|\bworking student\b|\bwerkstudent\b|\bnew grad\b", re.I)
STAGE_RE = re.compile(r"\b(pre-?seed|seed|series [a-d]|yc [wsf]\d\d|y ?combinator|\$\d+[mk] raised|just raised|recently raised|funded)\b", re.I)
BIG_RE = re.compile(r"\b(fortune 500|public company|nasdaq|nyse|\d{3,},?\d*\+? employees|10,?000|myworkdayjobs|workday\.com|\.gov\b|university|hospital|medicine|government|bechtel|lockheed|raytheon|boeing|imc trading|imc\b|flow traders|jane street|citadel|optiver|hudson river|two sigma|de shaw|jump trading|susquehanna|sig\b|databricks|snowflake|cloudflare|datadog|stripe|shopify|atlassian|salesforce|oracle|ibm|intel|amd|nvidia|qualcomm|cisco|dell|hp\b|accenture|deloitte|kpmg|pwc|ey\b|mckinsey|bain|bcg|jpmorgan|goldman|morgan stanley|blackrock|fidelity|vanguard|capital one|wells fargo|visa|mastercard|paypal|block\b|coinbase|robinhood|uber|lyft|airbnb|doordash|instacart|netflix|spotify|palantir|anduril|spacex|tesla|rivian|waymo|cruise\b|genentech|roche|novartis|pfizer|siemens|bosch|ericsson|nokia|philips|airbus|thales|bloomberg|reuters|nasa)\b", re.I)


def _first_line(text: str) -> str:
    soup = BeautifulSoup(text, "lxml")
    for br in soup.find_all(["p", "br"]):
        br.insert_before("\n")
    plain = html.unescape(soup.get_text("\n"))
    for line in plain.split("\n"):
        if line.strip():
            return line.strip()
    return ""


def parse_post(ch: dict) -> dict | None:
    text = ch.get("text") or ""
    if not text:
        return None
    first = _first_line(text)
    if "|" not in first and len(first) > 140:
        return None
    segs = [s.strip() for s in first.split("|")]
    name = normalize_company_name(re.sub(r"https?://\S+", "", segs[0])).strip()
    name = re.sub(r"\b(is hiring|hiring|now hiring)\b.*$", "", name, flags=re.I)
    name = re.sub(r"\s*[\(\[].*$", "", name)
    name = re.split(r"\s+[-–—:]\s+", name)[0].strip(" -:,|•")
    m_at = re.search(r"\s(?:@|at)\s+([A-Z][\w\.\-&' ]{1,40})$", name)
    if m_at:
        name = m_at.group(1).strip()
    if re.match(r"(?i)^(location|remote|onsite|hybrid|we|i|my|our|looking|seeking|hi|hello)\b", name):
        return None
    if not name or len(name) > 60 or len(name) < 2:
        return None
    soup = BeautifulSoup(text, "lxml")
    plain = html.unescape(soup.get_text(" "))
    links = [a.get("href") for a in soup.find_all("a", href=True)]
    website = None
    for l in links:
        d = domain_of(l)
        if d and not is_media_domain(d) and "greenhouse" not in d and "lever.co" not in d and "ashbyhq" not in d and "workable" not in d and "ycombinator" not in d:
            website = l
            break
    domain = domain_of(website) if website else None
    emails = clean_emails(EMAIL_RE.findall(plain))
    # also catch "name at domain dot com" obfuscation
    for m in re.finditer(r"([a-z0-9._\-]+)\s*(?:\[at\]|\(at\)|\s+at\s+)\s*([a-z0-9\-]+(?:\s*(?:\[dot\]|\(dot\)|\s+dot\s+|\.)\s*[a-z]{2,})+)", plain, re.I):
        local, dom = m.group(1), re.sub(r"\s*(\[dot\]|\(dot\)|\s+dot\s+)\s*", ".", m.group(2), flags=re.I)
        dom = dom.replace(" ", "")
        if re.fullmatch(r"[a-z0-9\-]+(\.[a-z0-9\-]+)+", dom, re.I) and 2 <= len(local) <= 40:
            emails.extend(clean_emails([f"{local}@{dom}"]))
    if not domain and emails:
        for e in emails:
            d = e.split("@")[1]
            if d not in ("gmail.com", "outlook.com", "hotmail.com", "yahoo.com", "protonmail.com", "icloud.com", "hey.com", "me.com", "pm.me"):
                domain = d
                website = "https://" + d
                break
    loc_text = " | ".join(segs[1:]) + " " + first
    region = detect_region(loc_text, domain)
    if region is None and re.search(r"\bremote\b", plain, re.I):
        region = "REMOTE"
    stage = STAGE_RE.search(plain)
    is_big = bool(BIG_RE.search(plain))
    roles = " | ".join(segs[1:4])
    return {
        "name": name,
        "website": website,
        "domain": domain,
        "region": region,
        "location": " | ".join(s for s in segs[1:] if detect_region(s) or re.search(r"remote|onsite|hybrid", s, re.I))[:200] or None,
        "description": first[:300],
        "source": "hn_hiring",
        "source_ref": f"https://news.ycombinator.com/item?id={ch.get('id')}",
        "article_url": f"https://news.ycombinator.com/item?id={ch.get('id')}",
        "funding_round": stage.group(0) if stage else None,
        "funding_date": (ch.get("created_at") or "")[:10] or None,
        "emails": emails,
        "has_internship": bool(INTERN_RE.search(plain)),
        "roles": roles[:300],
        "is_big": is_big,
        "author": ch.get("author"),
    }


async def discover(f: Fetcher, months: int | None = None) -> list[dict]:
    months = months or settings.hn_months
    res = await f.get_json(SEARCH, polite=False, robots=False)
    if not res:
        log.warning("HN search unavailable")
        return []
    stories = [h for h in res.get("hits", []) if "who is hiring" in (h.get("title") or "").lower()][:months]
    out = []
    for s in stories:
        item = await f.get_json(ITEM.format(id=s["objectID"]), polite=False, robots=False, max_bytes=30_000_000)
        if not item:
            continue
        n = 0
        for ch in item.get("children", []):
            p = parse_post(ch)
            if not p or p["is_big"]:
                continue
            if p["region"] and p["region"] not in settings.regions:
                continue
            p["funding_round"] = p["funding_round"] or "HN hiring"
            out.append(p)
            n += 1
        log.info("HN %s: %d usable posts", s.get("title"), n)
    return out
