"""SEC EDGAR Form D filings (US private placements). Only runs when SEC_USER_AGENT is set."""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone

from bs4 import BeautifulSoup

from ..config import settings
from ..http import Fetcher
from ..util import normalize_company_name

log = logging.getLogger("radar.sec")
SEARCH = "https://efts.sec.gov/LATEST/search-index?q=%22%22&forms=D&dateRange=custom&startdt={start}&enddt={end}&from={frm}"
DOC = "https://www.sec.gov/Archives/edgar/data/{cik}/{adsh}/primary_doc.xml"
FUND_RE = re.compile(r"\b(fund|capital|partners|holdings|lp|l\.p\.|trust|reit|real estate|properties|acquisition|spv|investments|ventures|equity|opportunit|portfolio|credit|income|asset|wealth|advisors|management)\b", re.I)
TECH_GROUPS = {"Other Technology", "Computers", "Telecommunications", "Biotechnology", "Other Health Care", "Business Services", "Other"}


def _txt(node, tag):
    el = node.find(tag) if node else None
    return el.get_text(strip=True) if el else None


async def _parse_doc(f: Fetcher, cik: str, adsh: str, headers: dict, hit: dict) -> dict | None:
    xml = await f.get_text(DOC.format(cik=int(cik), adsh=adsh.replace("-", "")), headers=headers, robots=False)
    if not xml:
        return None
    soup = BeautifulSoup(xml, "xml")
    issuer = soup.find("primaryIssuer")
    if not issuer:
        return None
    name = _txt(issuer, "entityName") or ""
    if FUND_RE.search(name) or not name:
        return None
    etype = _txt(issuer, "entityType") or ""
    if "Corporation" not in etype:
        return None
    group = _txt(soup, "industryGroupType") or ""
    if group not in TECH_GROUPS:
        return None
    sold = _txt(soup, "totalAmountSold")
    try:
        sold_i = int(float(sold)) if sold else None
    except ValueError:
        sold_i = None
    if sold_i is not None and sold_i > settings.max_funding_usd:
        return None
    if sold_i is not None and sold_i < 250_000:
        return None
    addr = issuer.find("issuerAddress")
    state = _txt(addr, "stateOrCountry") if addr else None
    city = _txt(addr, "city") if addr else None
    if state and len(state) != 2:
        return None
    first_sale = _txt(soup, "dateOfFirstSale")
    people = []
    for rp in soup.find_all("relatedPersonInfo"):
        pn = rp.find("relatedPersonName")
        if not pn:
            continue
        first, last = _txt(pn, "firstName"), _txt(pn, "lastName")
        rels = [r.get_text(strip=True) for r in rp.find_all("relationship")]
        if first and last:
            people.append({"name": f"{first.title()} {last.title()}", "title": ", ".join(rels) or None, "source": "sec_formd"})
    return {
        "name": normalize_company_name(name.title() if name.isupper() else name),
        "region": "US",
        "location": f"{city.title() if city else ''}, {state}".strip(", "),
        "source": "sec_formd",
        "source_ref": f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{adsh.replace('-', '')}/",
        "article_url": f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{adsh.replace('-', '')}/",
        "funding_amount_usd": sold_i,
        "funding_round": f"Form D ({group})",
        "funding_date": first_sale or hit.get("file_date"),
        "description": f"Form D filed {hit.get('file_date')}; industry {group}",
        "people": people,
    }


async def discover(f: Fetcher, days: int = 7) -> list[dict]:
    if not settings.sec_user_agent:
        log.info("SEC source skipped (set SEC_USER_AGENT in .env to enable)")
        return []
    headers = {"User-Agent": settings.sec_user_agent, "Accept-Encoding": "gzip, deflate"}
    end = datetime.now(timezone.utc).date()
    start = end - timedelta(days=days)
    hits = []
    frm = 0
    while frm < 2000:
        data = await f.get_json(SEARCH.format(start=start, end=end, frm=frm), headers=headers, robots=False, polite=True)
        if not data:
            break
        page = data.get("hits", {}).get("hits", [])
        hits.extend(page)
        if len(page) < 100:
            break
        frm += 100
    cands = []
    for h in hits:
        src = h.get("_source", {})
        if src.get("file_type") != "D":  # skip amendments
            continue
        name = (src.get("display_names") or [""])[0]
        if FUND_RE.search(name) or (src.get("inc_states") or [""])[0] not in {"DE", "CA", "NY", "MA", "TX", "WA", "CO", "IL", "FL", "GA", "NC", "UT", "PA", "NJ", "VA", "MN", "OR", "AZ", "MD", "OH", "MI", "TN", "WI", "MO", "IN", "NV", "DC", "CT"}:
            continue
        cands.append(h)
    log.info("SEC: %d Form D filings, %d candidate issuers", len(hits), len(cands))
    sem = asyncio.Semaphore(4)

    async def one(h):
        async with sem:
            src = h["_source"]
            return await _parse_doc(f, src["ciks"][0], src["adsh"], headers, src)

    docs = await asyncio.gather(*[one(h) for h in cands])
    out = [d for d in docs if d]
    log.info("SEC: %d tech-ish operating companies", len(out))
    return out
