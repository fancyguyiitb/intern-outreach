"""Funding announcements from startup-news RSS feeds and Google News RSS queries."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from time import mktime

import feedparser
from bs4 import BeautifulSoup

from ..config import settings
from ..http import Fetcher
from ..util import detect_region, domain_of, is_media_domain, normalize_company_name, parse_money

log = logging.getLogger("radar.news")

FEEDS = {
    # url: default region tag
    "https://techcrunch.com/category/startups/feed/": None,
    "https://techcrunch.com/category/venture/feed/": None,
    "https://news.crunchbase.com/feed/": None,
    "https://www.eu-startups.com/feed/": "EU",
    "https://tech.eu/feed/": "EU",
    "https://sifted.eu/feed": "EU",
    "https://siliconcanals.com/feed/": "EU",
    "https://www.uktech.news/feed": "UK",
    "https://news.google.com/rss/search?q=startup+%22raises%22+(%22seed%22+OR+%22series+a%22+OR+%22pre-seed%22)+when:7d&hl=en-US&gl=US&ceid=US:en": None,
    "https://news.google.com/rss/search?q=startup+%22raises%22+(%22seed%22+OR+%22series+a%22)+(europe+OR+berlin+OR+london+OR+paris+OR+amsterdam+OR+stockholm)+when:7d&hl=en-GB&gl=GB&ceid=GB:en": None,
    "https://news.google.com/rss/search?q=%22secures%22+(%22seed%22+OR+%22series+a%22)+funding+startup+when:7d&hl=en-US&gl=US&ceid=US:en": None,
    "https://www.uktech.news/feed": "UK",
    "https://www.maddyness.com/uk/feed/": "UK",
    "https://www.startupticker.ch/en/news?format=feed&type=rss": "EU",
    "https://arcticstartup.com/feed/": "EU",
    "https://www.therecursive.com/feed/": "EU",
    "https://techfundingnews.com/feed/": None,
    "https://www.finsmes.com/feed": None,
    "https://www.geekwire.com/fundings/feed/": "US",
    "https://www.builtinnyc.com/rss.xml": "US",
    "https://www.alleywatch.com/feed/": "US",
    "https://technical.ly/feed/": "US",
}

GEOS = [
    "germany", "berlin", "munich", "france", "paris", "netherlands", "amsterdam", "sweden", "stockholm", "denmark",
    "copenhagen", "finland", "helsinki", "norway", "oslo", "spain", "madrid", "barcelona", "italy", "milan",
    "switzerland", "zurich", "ireland", "dublin", "poland", "warsaw", "austria", "vienna", "belgium", "portugal",
    "lisbon", "estonia", "czech", "london", "uk", "manchester", "cambridge", "san francisco", "new york", "boston",
    "austin", "seattle", "los angeles", "chicago", "denver", "miami", "atlanta", "washington dc",
]
ROUNDS = ["seed", "pre-seed", "series a"]
for _geo in GEOS:
    _q = f'startup raises ("seed" OR "pre-seed" OR "series a") "{_geo}" when:14d'
    FEEDS["https://news.google.com/rss/search?q=" + __import__("urllib.parse").parse.quote_plus(_q) + "&hl=en-US&gl=US&ceid=US:en"] = None
for _r in ROUNDS:
    for _verb in ("raises", "secures", "closes", "lands"):
        _q = f'startup {_verb} "{_r}" when:14d'
        FEEDS["https://news.google.com/rss/search?q=" + __import__("urllib.parse").parse.quote_plus(_q) + "&hl=en-US&gl=US&ceid=US:en"] = None

VERBS = r"(?i:raises|raised|lands|secures|secured|closes|closed|bags|nabs|snags|scores|collects|picks up|gets|grabs|banks|pulls in|brings in|rakes in|pockets|wins)"
WORD = r"[A-Z0-9][\w\.\-&'’]*"
TITLE_RE = re.compile(
    rf"(?P<company>{WORD}(?:\s+{WORD}){{0,3}})\s+{VERBS}\s+(?i:(?:a\s+|an\s+|its\s+|another\s+|whopping\s+|massive\s+|fresh\s+|new\s+|over\s+|nearly\s+|about\s+|around\s+|more than\s+)*)"
    r"(?P<cur>\$|€|£|US\$|USD\s?|EUR\s?|GBP\s?|CHF\s?|SEK\s?|NOK\s?|DKK\s?)?\s?(?P<amount>\d+(?:[\.,]\d+)?)\s?(?P<unit>(?i:[MKB]\b|million|billion|mn|bn|k\b))?",
)
TITLE_NOAMT_RE = re.compile(rf"(?P<company>{WORD}(?:\s+{WORD}){{0,3}})\s+{VERBS}\s+(?i:(?:a\s+|an\s+|its\s+|new\s+|fresh\s+)*)(?P<round>(?i:pre-?seed|seed|series\s+[a-d]|angel)\b)")
ROUND_RE = re.compile(r"\b(pre-?seed|seed|series\s+[a-d]\b|angel|bridge|extension|pre-?series\s+a|growth)\b", re.I)
BAD_FIRST_WORDS = {"the", "this", "how", "why", "what", "a", "an", "its", "startup", "startups", "vc", "fund", "funds", "venture", "exclusive", "report", "sources", "founder", "founders", "investors", "investor", "ex", "former", "san", "new", "los", "silicon"}
GENERIC_WORDS = {"ai", "labs", "lab", "technologies", "technology", "tech", "games", "robotics", "biosciences", "bio", "biotech", "space", "health", "startup", "company", "group", "systems", "software", "platform", "capital", "ventures", "partners", "studio", "studios", "networks", "network", "energy", "therapeutics", "pharma", "medical", "security", "data", "cloud", "digital", "solutions", "finance", "fintech", "mobility", "waves", "dots", "shake", "pure", "francisco", "york", "based", "firm", "unicorn", "maker", "developer", "provider", "giant"}
NON_TARGET_GEO = re.compile(r"\b(india\w*|bengaluru|bangalore|mumbai|delhi|hyderabad|chennai|pune|china|chinese|beijing|shanghai|shenzhen|singapore\w*|israel\w*|tel aviv|austral\w*|sydney|melbourne|canad\w*|toronto|vancouver|montreal|japan\w*|tokyo|korea\w*|seoul|africa\w*|nigeria\w*|kenya\w*|lagos|nairobi|latam|latin america|brazil\w*|mexic\w*|são paulo|sao paulo|dubai|uae|saudi|mena|pakistan\w*|indonesia\w*|jakarta|vietnam\w*|philippin\w*|thai\w*|bangkok|hong kong|taiwan\w*|new zealand|turk\w*|istanbul|egypt\w*|cairo|colombia\w*|chile\w*|argentin\w*|peru\w*)\b", re.I)
TARGET_GEO = re.compile(r"\b(us|u\.s\.|usa|american|europe\w*|berlin|munich|london|paris|amsterdam|stockholm|copenhagen|helsinki|dublin|madrid|barcelona|lisbon|milan|zurich|vienna|san francisco|new york|boston|austin|seattle|los angeles|chicago|denver|miami|british|german|french|dutch|swedish|danish|finnish|spanish|italian|swiss|austrian|irish|belgian|polish|portuguese|norwegian|estonian)\b", re.I)
NON_TARGET_TLDS = {"ca", "in", "au", "com.au", "co.in", "co.jp", "jp", "cn", "sg", "co.id", "id", "il", "co.il", "kr", "co.kr", "br", "com.br", "mx", "ng", "ke", "za", "co.za", "ae", "tw", "hk", "nz", "co.nz", "tr", "com.tr", "pk", "vn", "ph", "th"}


def parse_title(title: str) -> dict | None:
    t = re.sub(r"\s+[-|–]\s+[^-|–]+$", "", title.strip())  # strip " - Publisher"
    t = re.sub(r"^(?i:exclusive|breaking|scoop|report|funding|deal)\s*[:|]\s*", "", t)
    t = t.replace("\u2019s", "'s")
    t = re.sub(r"\b[\w\-]+-based\s+", "", t)
    m = TITLE_RE.search(t) or TITLE_NOAMT_RE.search(t)
    if not m:
        return None
    company = m.group("company")
    # drop possessive owners: "Jeff Dean's startup Foo" -> handled by case split; "Foo's" -> Foo
    company = re.sub(r"['’]s$", "", company)
    company = normalize_company_name(company)
    words = company.split()
    while words and words[0].lower() in BAD_FIRST_WORDS:
        words = words[1:]
    company = " ".join(words)
    if not words or len(company) < 2 or len(words) > 4:
        return None
    if all(w.lower() in GENERIC_WORDS for w in words):
        return None
    if words[-1].lower() in {"startup", "company", "firm", "unicorn", "maker", "developer", "provider", "giant", "platform"}:
        return None
    gd = m.groupdict()
    amount = parse_money(gd["amount"], gd.get("unit"), gd.get("cur")) if gd.get("amount") else None
    if amount is not None and gd.get("unit") is None and amount < 1000:
        amount = None  # "$5" style broken parses
    rnd = ROUND_RE.search(t)
    return {
        "name": company,
        "funding_amount_usd": amount,
        "funding_round": rnd.group(0).title() if rnd else None,
    }


def _entry_date(e) -> str | None:
    for k in ("published_parsed", "updated_parsed"):
        if e.get(k):
            try:
                return datetime.fromtimestamp(mktime(e[k]), tz=timezone.utc).strftime("%Y-%m-%d")
            except Exception:
                pass
    return None


def _links_from_entry(e) -> list[str]:
    html = ""
    for c in e.get("content", []) or []:
        html += c.get("value", "")
    html += e.get("summary", "") or ""
    soup = BeautifulSoup(html, "lxml")
    return [a.get("href") for a in soup.find_all("a", href=True)]


def _pick_company_link(links: list[str], name: str) -> str | None:
    from .. import resolve
    for l in links:
        d = domain_of(l)
        if not d or is_media_domain(d):
            continue
        if resolve._plausible(name, d):
            return f"https://{d}"
    return None


async def _parse_feed(f: Fetcher, url: str, default_region: str | None, cutoff: datetime) -> list[dict]:
    text = await f.get_text(url, polite="news.google.com" in url, robots=False)
    if not text:
        if "paged=" not in url:
            log.warning("feed unavailable: %s", url[:80])
        return []
    feed = feedparser.parse(text)
    out = []
    for e in feed.entries:
        title = e.get("title") or ""
        parsed = parse_title(title)
        if not parsed:
            continue
        d = _entry_date(e)
        if d and datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc) < cutoff:
            continue
        if parsed["funding_amount_usd"] and parsed["funding_amount_usd"] > settings.max_funding_usd:
            continue
        summary = BeautifulSoup(e.get("summary", "") or "", "lxml").get_text(" ")
        blob = f"{title} {summary}"
        if NON_TARGET_GEO.search(blob) and not TARGET_GEO.search(blob):
            continue
        region = detect_region(blob) or default_region
        if region and region not in settings.regions:
            continue
        website = _pick_company_link(_links_from_entry(e), parsed["name"])
        wd = domain_of(website)
        if wd and (wd.rsplit(".", 1)[-1] in NON_TARGET_TLDS or ".".join(wd.split(".")[-2:]) in NON_TARGET_TLDS):
            continue
        out.append({
            **parsed,
            "website": website,
            "domain": domain_of(website),
            "region": region,
            "description": summary[:300].strip() or None,
            "source": "news",
            "domain_resolved": 0 if website else 1,
            "source_ref": e.get("link"),
            "article_url": e.get("link"),
            "funding_date": d,
        })
    return out


async def discover(f: Fetcher) -> list[dict]:
    import asyncio
    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.lookback_days)
    jobs = []
    for u, r in FEEDS.items():
        if "news.google.com" in u:
            jobs.append((u, r))
            continue
        for page in range(1, settings.feed_pages + 1):  # WordPress-style feeds page back in time
            jobs.append((u if page == 1 else u + ("&" if "?" in u else "?") + f"paged={page}", r))
    results = await asyncio.gather(*[_parse_feed(f, u, r, cutoff) for u, r in jobs])
    merged: dict[str, dict] = {}
    for batch in results:
        for c in batch:
            key = c["name"].lower()
            if key in merged:
                for k, v in c.items():
                    if v and not merged[key].get(k):
                        merged[key][k] = v
            else:
                merged[key] = c
    log.info("news: %d funding announcements", len(merged))
    return list(merged.values())
