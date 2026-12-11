"""Async MX lookup (dnspython), sorted by preference, with the RFC 5321 A-record fallback noted
(A-only domains are `unknown`, never `valid`). Provider detection from the MX host name."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

import dns.asyncresolver
import dns.exception
import dns.resolver

log = logging.getLogger("enricher.mx")

_PROVIDERS = [
    ("google", ("google.com", "googlemail.com")),
    ("microsoft", ("outlook.com", "protection.outlook.com", "hotmail.com", "office365.com")),
    ("zoho", ("zoho.com", "zoho.in", "zoho.eu", "zohomail")),
    ("titan", ("titan.email",)),
    ("godaddy", ("secureserver.net",)),
    ("proofpoint", ("pphosted.com", "ppe-hosted.com")),
    ("mimecast", ("mimecast.com", "mimecast.co.za")),
    ("rediff", ("rediffmailpro.com", "rediff.com")),
    ("yandex", ("yandex.net", "yandex.ru")),
    ("protonmail", ("protonmail.ch", "proton.me")),
    ("cloudflare", ("mx.cloudflare.net",)),
    ("mailgun", ("mailgun.org",)),
    ("amazon", ("amazonaws.com",)),
]


def provider_for(mx_host: str) -> str:
    h = (mx_host or "").lower().rstrip(".")
    for name, suffixes in _PROVIDERS:
        if any(h == s or h.endswith("." + s) or s in h for s in suffixes):
            return name
    return "other"


@dataclass
class MXResult:
    domain: str
    hosts: list[str] = field(default_factory=list)   # preference order
    has_a: bool = False
    error: str = ""

    @property
    def status(self) -> str:
        if self.hosts:
            return "ok"
        if self.has_a:
            return "a_only"
        return "none"

    @property
    def primary(self) -> str | None:
        return self.hosts[0] if self.hosts else None

    @property
    def provider(self) -> str:
        return provider_for(self.primary or "")


async def lookup_mx(domain: str, timeout: float = 6.0) -> MXResult:
    res = MXResult(domain)
    resolver = dns.asyncresolver.Resolver()
    resolver.lifetime = timeout
    try:
        answers = await resolver.resolve(domain, "MX")
        pairs = sorted((int(r.preference), str(r.exchange).rstrip(".").lower()) for r in answers)
        # a single "." (null MX, RFC 7505) means the domain accepts no mail
        res.hosts = [h for _, h in pairs if h and h != ""]
        if res.hosts:
            return res
    except dns.resolver.NXDOMAIN:
        res.error = "NXDOMAIN"
        return res
    except (dns.resolver.NoAnswer, dns.resolver.NoNameservers):
        pass
    except dns.exception.Timeout:
        res.error = "dns timeout"
        return res
    except dns.exception.DNSException as exc:
        res.error = f"dns error: {exc}"
        return res
    for rtype in ("A", "AAAA"):
        try:
            await resolver.resolve(domain, rtype)
            res.has_a = True
            break
        except dns.exception.DNSException:
            continue
    return res
