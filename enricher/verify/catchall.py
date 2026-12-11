"""Catch-all test: a random, impossible address accepted by RCPT TO means every guess at that domain is
unprovable. Idea from coldreach verify/catchall.py (MIT); probed directly over SMTP here."""
from __future__ import annotations

import secrets
import string

from .smtp_probe import ProbeResult, SmtpProber

_ALPHABET = string.ascii_lowercase + string.digits


def random_address(domain: str) -> str:
    return "zz-" + "".join(secrets.choice(_ALPHABET) for _ in range(12)) + "@" + domain


async def check_catchall(prober: SmtpProber, domain: str, mx_host: str, provider: str) -> tuple[bool | None, ProbeResult]:
    """(is_catch_all, probe) where is_catch_all is None when the server would not say."""
    r = await prober.probe(random_address(domain), mx_host, provider=provider, domain=domain)
    if r.result == "valid":
        return True, r
    if r.result == "invalid":
        return False, r
    return None, r
