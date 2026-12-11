"""RFC syntax check + normalisation (email-validator). No network. From coldreach verify/syntax.py (MIT)."""
from __future__ import annotations

from email_validator import EmailNotValidError, validate_email


def check_syntax(email: str) -> tuple[bool, str, str]:
    """(ok, normalised_email, reason)."""
    e = (email or "").strip()
    if not e or "@" not in e:
        return False, e.lower(), "missing @"
    try:
        v = validate_email(e, check_deliverability=False, allow_smtputf8=False, globally_deliverable=False)
    except EmailNotValidError as exc:
        return False, e.lower(), str(exc)
    return True, v.normalized.lower(), ""
