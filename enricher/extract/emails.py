"""Email addresses on a page: mailto: links first, then plain text, then obfuscated forms.

Ported from coldreach `sources/web_crawler.py` (MIT, (c) 2024 Dhruv Mojila), see docs/enricher/third_party.md.
Changes: keeps only addresses at the company's domain, tags generic vs personal local parts,
free-mail detection, and no TLS verification is disabled anywhere (we go through our fetcher)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from html import unescape

_EMAIL_RE = re.compile(
    r"(?<![\w.+-])([a-zA-Z0-9][a-zA-Z0-9._%+\-]{0,63}@[a-zA-Z0-9][a-zA-Z0-9.\-]{0,252}\.[a-zA-Z]{2,24})(?![\w-])",
)
_OBFUSCATED_RE = re.compile(
    r"([a-zA-Z0-9._%+\-]{1,64})\s*(?:\[\s*at\s*\]|\(\s*at\s*\)|\{\s*at\s*\}|\s+at\s+|&#64;|&commat;)\s*"
    r"([a-zA-Z0-9\-]{1,63}(?:\s*(?:\[\s*dot\s*\]|\(\s*dot\s*\)|\.)\s*[a-zA-Z0-9\-]{1,63})+)",
    re.IGNORECASE,
)
_MAILTO_RE = re.compile(r"""href\s*=\s*["']\s*mailto:([^"'?\s>]+)""", re.IGNORECASE)

_ASSET_TLDS = frozenset("png jpg jpeg gif svg webp ico css js woff woff2 ttf eot map json pdf mp4 avif".split())

GENERIC_LOCALS = frozenset(
    "info contact contactus hello hi hey team careers career jobs job hiring hr recruit recruiting recruitment "
    "talent people support help sales admin press media founders founder legal privacy security office enquiry "
    "enquiries inquiry inquiries marketing partnerships partners billing accounts invest investors work join "
    "joinus apply applications noreply no-reply donotreply mail email webmaster postmaster abuse feedback "
    "business bd grievance compliance dpo nodal customercare care service services ops operations".split()
)

FREE_MAIL_DOMAINS = frozenset(
    "gmail.com googlemail.com yahoo.com yahoo.co.in yahoo.in ymail.com rediffmail.com rediff.com hotmail.com "
    "outlook.com live.com msn.com icloud.com me.com proton.me protonmail.com aol.com zoho.com zohomail.in "
    "mail.com gmx.com yandex.com fastmail.com hey.com pm.me".split()
)


@dataclass(frozen=True)
class FoundEmail:
    email: str
    how: str  # mailto | text | obfuscated


def _normalise(addr: str) -> str | None:
    addr = unescape(addr).strip().strip(".,;:<>()[]\"'").lower()
    addr = re.sub(r"\s+", "", addr)
    if addr.count("@") != 1:
        return None
    local, dom = addr.split("@")
    if not local or not dom or "." not in dom:
        return None
    if dom.rsplit(".", 1)[-1] in _ASSET_TLDS:
        return None
    if re.match(r"^u[0-9a-f]{3,4}", local) and len(local) > 6 and not local.startswith("user"):
        return None  # JS unicode-escape artifact like u003cabc@
    if any(ch in local for ch in "<>\"'(),:;") or ".." in addr:
        return None
    return f"{local}@{dom}"


def extract_emails(html: str, domain: str | None = None) -> list[FoundEmail]:
    """Unique addresses, mailto first. If `domain` is given, keep only that domain and its subdomains."""
    found: list[FoundEmail] = []
    seen: set[str] = set()

    def add(raw: str, how: str) -> None:
        e = _normalise(raw)
        if not e or e in seen:
            return
        if domain and not belongs_to(e, domain):
            return
        seen.add(e)
        found.append(FoundEmail(e, how))

    for m in _MAILTO_RE.finditer(html):
        add(m.group(1), "mailto")
    for m in _EMAIL_RE.finditer(html):
        add(m.group(1), "text")
    for m in _OBFUSCATED_RE.finditer(html):
        dom = re.sub(r"\s*(?:\[\s*dot\s*\]|\(\s*dot\s*\))\s*", ".", m.group(2), flags=re.I)
        dom = re.sub(r"\s+", "", dom)
        add(f"{m.group(1)}@{dom}", "obfuscated")
    return found


def belongs_to(email: str, domain: str) -> bool:
    d = email.rsplit("@", 1)[-1].lower()
    domain = domain.lower()
    return d == domain or d.endswith("." + domain)


def is_generic(email: str) -> bool:
    local = email.split("@", 1)[0].lower()
    base = re.split(r"[+\-_.]", local)[0]
    return local in GENERIC_LOCALS or base in GENERIC_LOCALS or local.isdigit()


def is_free_mail(email_or_domain: str) -> bool:
    d = email_or_domain.rsplit("@", 1)[-1].lower()
    return d in FREE_MAIL_DOMAINS


def email_domain(email: str) -> str:
    return email.rsplit("@", 1)[-1].lower()


_ACADEMIC = (".ac.in", ".edu", ".edu.in", ".ac.uk", ".edu.au", ".ac.", ".res.in", ".nic.in", ".gov.in", ".gov")


def is_academic_or_gov(email_or_domain: str) -> bool:
    """College / government addresses are a person's, never a company's domain."""
    d = "." + email_or_domain.rsplit("@", 1)[-1].lower()
    return any(d.endswith(suf) or (suf.endswith(".") and suf in d) for suf in _ACADEMIC)
