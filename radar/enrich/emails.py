"""Email intelligence: MX check, pattern inference from known emails, candidate generation."""
from __future__ import annotations

import asyncio
import logging
import re
from functools import lru_cache

import dns.resolver

from ..util import ascii_fold, split_name

log = logging.getLogger("radar.emails")

PATTERNS = {
    "first": lambda f, l: f,
    "first.last": lambda f, l: f"{f}.{l}" if l else None,
    "firstlast": lambda f, l: f"{f}{l}" if l else None,
    "flast": lambda f, l: f"{f[0]}{l}" if l else None,
    "first_last": lambda f, l: f"{f}_{l}" if l else None,
    "first-last": lambda f, l: f"{f}-{l}" if l else None,
    "firstl": lambda f, l: f"{f}{l[0]}" if l else None,
    "f.last": lambda f, l: f"{f[0]}.{l}" if l else None,
    "last": lambda f, l: l if l else None,
    "last.first": lambda f, l: f"{l}.{f}" if l else None,
}
DEFAULT_ORDER = ["first", "first.last"]  # what small startups overwhelmingly use

_resolver = dns.resolver.Resolver()
_resolver.timeout = 3
_resolver.lifetime = 5


@lru_cache(maxsize=10000)
def _mx_sync(domain: str) -> bool:
    try:
        ans = _resolver.resolve(domain, "MX")
        return len(ans) > 0
    except Exception:
        try:
            _resolver.resolve(domain, "A")
            return True  # some tiny startups receive on A record
        except Exception:
            return False


async def has_mx(domain: str) -> bool:
    return await asyncio.to_thread(_mx_sync, domain)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z]", "", ascii_fold(s).lower())


def infer_pattern(people: list[dict], emails: list[str], domain: str) -> str | None:
    """Given people (name) and emails found on the site, work out which pattern the company uses."""
    locals_ = {e.split("@")[0].lower() for e in emails if e.endswith("@" + domain)}
    if not locals_:
        return None
    votes: dict[str, int] = {}
    for p in people:
        f, l = split_name(p["name"])
        f, l = _norm(f), _norm(l)
        if not f:
            continue
        for name, fn in PATTERNS.items():
            cand = fn(f, l)
            if cand and cand in locals_:
                votes[name] = votes.get(name, 0) + 1
    if not votes:
        return None
    return max(votes, key=votes.get)


def match_email_to_person(email: str, people: list[dict], domain: str) -> dict | None:
    if not email.endswith("@" + domain):
        return None
    local = email.split("@")[0].lower()
    for p in people:
        f, l = split_name(p["name"])
        f, l = _norm(f), _norm(l)
        if not f:
            continue
        for fn in PATTERNS.values():
            if fn(f, l) == local:
                return p
    return None


def candidates(person: dict, domain: str, pattern: str | None) -> list[tuple[str, str]]:
    """Return [(email, confidence)] for one person."""
    f, l = split_name(person["name"])
    f, l = _norm(f), _norm(l)
    if not f or len(f) < 2:
        return []
    out = []
    if pattern and PATTERNS[pattern](f, l):
        out.append((f"{PATTERNS[pattern](f, l)}@{domain}", "pattern"))
    for p in DEFAULT_ORDER:
        e = PATTERNS[p](f, l)
        if e and (f"{e}@{domain}", "pattern") not in out:
            out.append((f"{e}@{domain}", "guess"))
    return out[:3]
