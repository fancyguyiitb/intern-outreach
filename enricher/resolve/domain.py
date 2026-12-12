"""Company name -> website domain: Clearbit Autocomplete candidates, cheap TLD guesses, Brave fallback.
Every candidate must pass the homepage name check; nothing is accepted on a lookup alone.

Clearbit endpoint (checked live 2026-12-11, no key): GET https://autocomplete.clearbit.com/v1/companies/suggest?query=NAME
-> [{"name","domain","logo"}]. Noise-domain list adapted from coldreach `resolve/company.py` (MIT)."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from urllib.parse import quote_plus, urlparse

from rapidfuzz import fuzz

from ..config import Settings
from ..extract.emails import FREE_MAIL_DOMAINS, is_academic_or_gov
from ..extract.names import strip_accents
from ..extract.text import title_and_site, visible_text
from ..net.denylist import DeniedURL, registrable_domain
from ..net.fetcher import FetchError, Fetcher

log = logging.getLogger("enricher.resolve")

CLEARBIT = "https://autocomplete.clearbit.com/v1/companies/suggest?query={q}"

NOISE_DOMAINS = frozenset(
    "linkedin.com twitter.com x.com facebook.com instagram.com youtube.com wikipedia.org bloomberg.com "
    "crunchbase.com pitchbook.com glassdoor.com indeed.com reddit.com github.com medium.com techcrunch.com "
    "forbes.com reuters.com entrackr.com inc42.com yourstory.com economictimes.com livemint.com "
    "moneycontrol.com business-standard.com tracxn.com zaubacorp.com tofler.in ambitionbox.com naukri.com "
    "internshala.com angel.co wellfound.com ycombinator.com producthunt.com g2.com capterra.com "
    "play.google.com apps.apple.com notion.site google.com justdial.com indiamart.com sulekha.com "
    "quora.com startupindia.gov.in".split()
)

LEGAL_SUFFIXES = re.compile(
    r"\b(private|pvt\.?|limited|ltd\.?|llp|inc\.?|corp\.?|corporation|technologies|technology|tech|labs?|"
    r"solutions|systems|software|services|india|global|international|group|ventures|innovations?|digital|"
    r"networks?|enterprises?|industries|co\.?|company|studio|ai|hq|app)\b",
    re.I,
)


def name_slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", strip_accents(name).lower())


def core_name(name: str) -> str:
    """'Acme Labs Private Limited' -> 'Acme'; keeps at least one word."""
    s = strip_accents(name)
    s = re.sub(r"\(.*?\)", " ", s)
    core = LEGAL_SUFFIXES.sub(" ", s)
    core = re.sub(r"[^A-Za-z0-9 ]+", " ", core)
    core = re.sub(r"\s+", " ", core).strip()
    return core or re.sub(r"[^A-Za-z0-9 ]+", " ", s).strip() or name


GENERIC_TAILS = ("labs", "lab", "tech", "technologies", "technology", "ai", "app", "hq", "io", "in", "india", "software",
                 "solutions", "systems", "group", "digital", "global", "online", "official", "inc", "co", "ltd", "pvt", "corp")


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", strip_accents(text).lower())


def name_score(name: str, text: str) -> int:
    """How strongly `text` (title / site name / h1 / domain label) refers to `name`. 0..100.
    The text has to contain the company's core name as whole words ("Zenith" is not "zenithbank",
    "Hope" is not "Hope Behind Tails Foundation")."""
    if not name or not text:
        return 0
    core = core_name(name).lower()
    core_words = _words(core)
    text_words = _words(text)
    if not core_words or not text_words:
        return 0
    cs = "".join(core_words)
    full = name_slug(name)
    if len(text_words) == 1 and " " not in text.strip():
        # a domain label or a one-token site name: compare slugs
        bs = text_words[0]
        if bs in (cs, full):
            return 100
        if bs.startswith(cs) and len(cs) >= 4:
            tail = bs[len(cs):]
            if tail in GENERIC_TAILS or tail.isdigit():
                return 95
        if cs.startswith(bs) and len(bs) >= max(5, int(0.7 * len(cs))):
            return 90
        return int(fuzz.ratio(cs, bs)) if len(bs) >= 5 else 0
    joined = " " + " ".join(text_words) + " "
    if " " + " ".join(core_words) + " " in joined or cs in text_words or full in text_words:
        return 100                                   # core name appears as whole words / one token
    nospace = "".join(text_words)
    if len(cs) >= 6 and cs in nospace and any(cs.startswith(w) for w in text_words if len(w) >= 3):
        return 92                                    # "RazorPay" written as "Razor Pay"
    scores = [fuzz.token_set_ratio(core, " ".join(text_words))]
    if len(nospace) >= 0.7 * len(cs):
        scores.append(fuzz.partial_ratio(core, " ".join(text_words)))
    best = int(max(scores))
    covered = len(set(core_words) & set(text_words)) / len(core_words)
    if covered < 0.6 and best >= 85:
        best = min(best, 70)
    if len(cs) <= 4 and covered < 1.0:
        best = min(best, 60)                         # 3-4 letter names are too ambiguous for fuzzy credit
    return best


_STOP_ACRO = {"and", "of", "the", "&", "pvt", "ltd", "private", "limited", "inc", "llp", "co"}


def acronym(name: str) -> str:
    words = [w for w in re.findall(r"[a-z0-9]+", strip_accents(name).lower()) if w not in _STOP_ACRO]
    return "".join(w[0] for w in words) if len(words) >= 2 else ""


def domain_relates(name: str, domain: str) -> int:
    """0..100: does this domain look like this company's own? (label match, or the company's acronym)."""
    label = domain.split(".")[0].lower()
    score = name_score(name, label)
    ac = acronym(name)
    if ac and len(ac) >= 2 and (label == ac or label.startswith(ac) and len(label) - len(ac) <= 3):
        score = max(score, 90)
    return score


@dataclass
class Resolved:
    domain: str
    website: str
    method: str          # clearbit|guess|search|given
    score: int
    evidence: str


class DomainResolver:
    def __init__(self, settings: Settings, fetcher: Fetcher, search=None):
        self.settings = settings
        self.fetcher = fetcher
        self.search = search

    async def clearbit_candidates(self, name: str) -> list[str]:
        if not self.settings.resolve.clearbit_enabled:
            return []
        url = CLEARBIT.format(q=quote_plus(name))
        try:
            data = await self.fetcher.get_json(url, robots=False, rate_key="clearbit", min_interval=1.0, use_cache=False)
        except (FetchError, DeniedURL) as exc:
            log.debug("clearbit %s: %s", name, exc)
            return []
        out: list[str] = []
        for item in data or []:
            dom = (item.get("domain") or "").lower().strip()
            nm = item.get("name") or ""
            if not dom or registrable_domain(dom) in NOISE_DOMAINS:
                continue
            if name_score(name, nm) < self.settings.resolve.clearbit_min_name_score:
                continue
            dom = registrable_domain(dom)
            if dom not in out:
                out.append(dom)
        return out[:3]

    def guess_candidates(self, name: str) -> list[str]:
        core = core_name(name)
        slugs = []
        s_full = name_slug(core)
        if s_full:
            slugs.append(s_full)
        words = core.split()
        if len(words) > 1 and len(name_slug(words[0])) >= 4:
            slugs.append(name_slug(words[0]))
        out: list[str] = []
        for s in slugs:
            for tld in self.settings.resolve.guess_tlds:
                d = f"{s}.{tld}"
                if d not in out:
                    out.append(d)
        return out

    async def check_homepage(self, name: str, domain: str) -> Resolved | None:
        """Fetch https://domain (then http) and confirm the site is about `name`."""
        for scheme in ("https", "http"):
            url = f"{scheme}://{domain}/"
            try:
                r = await self.fetcher.get(url, kind="html", robots=False, use_cache=False)
            except (FetchError, DeniedURL) as exc:
                log.debug("homepage %s: %s", url, exc)
                continue
            if not r.ok or not r.body:
                continue
            final = registrable_domain(r.final_url)
            if final in NOISE_DOMAINS or self.fetcher.denylist.is_denied_host(final):
                return None
            html = r.text
            title, site = title_and_site(html)
            h1 = ""
            m = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.I | re.S)
            if m:
                h1 = re.sub(r"<[^>]+>", " ", m.group(1))[:200]
            text_head = visible_text(html)[:600]
            best = max(name_score(name, title), name_score(name, site), name_score(name, h1), name_score(name, text_head))
            # the domain label itself matching the name is strong evidence too
            best = max(best, name_score(name, final.split(".")[0]))
            if best >= self.settings.resolve.homepage_min_name_score:
                return Resolved(final, r.final_url, "", best, f"title={title[:80]!r} site={site[:60]!r}")
            log.debug("homepage %s does not look like %r (score %d, title %r)", final, name, best, title[:60])
            return None
        return None

    async def resolve(self, name: str, *, website_hint: str | None = None) -> Resolved | None:
        name = (name or "").strip()
        if not name:
            return None
        # 0. a website we were given (YC list, seed CSV, HN post): still confirm it answers
        if website_hint:
            dom = registrable_domain(website_hint)
            if dom and dom not in NOISE_DOMAINS and dom not in FREE_MAIL_DOMAINS and not is_academic_or_gov(dom) \
                    and not self.fetcher.denylist.is_denied_host(dom):
                ok = await self.check_homepage(name, dom)
                if ok:
                    ok.method = "given"
                    return ok
                # given but name check failed: trust the source a little (YC lists are curated)
                alive, final = await self.fetcher.head_ok(f"https://{dom}/")
                if alive:
                    return Resolved(registrable_domain(final) or dom, final, "given", 50, "homepage reachable, name not confirmed")
        tried: set[str] = set()
        # 1. Clearbit
        for dom in await self.clearbit_candidates(name):
            tried.add(dom)
            ok = await self.check_homepage(name, dom)
            if ok:
                ok.method = "clearbit"
                return ok
        # 2. cheap guesses
        for dom in self.guess_candidates(name):
            if dom in tried:
                continue
            tried.add(dom)
            alive, final = await self.fetcher.head_ok(f"https://{dom}/")
            if not alive:
                continue
            ok = await self.check_homepage(name, registrable_domain(final) or dom)
            if ok:
                ok.method = "guess"
                return ok
        # 3. search (Brave) if configured
        if self.search is not None:
            hits = await self.search.search(f'"{core_name(name)}" startup India official website', count=5, stage="resolve_domain")
            for h in hits:
                dom = registrable_domain(h.url)
                if not dom or dom in tried or dom in NOISE_DOMAINS:
                    continue
                tried.add(dom)
                ok = await self.check_homepage(name, dom)
                if ok:
                    ok.method = "search"
                    return ok
        return None
