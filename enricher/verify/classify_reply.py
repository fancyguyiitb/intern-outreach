"""SMTP reply -> valid | invalid | blocked | unknown, exactly as the table in PLAN §8.

Conservative by design: anything we cannot read as a clear yes or a clear "no such user" is `unknown`,
which parks the contact instead of marking it sendable."""
from __future__ import annotations

import re

_USER_UNKNOWN = re.compile(
    r"user unknown|unknown user|no such user|no such recipient|does not exist|doesn'?t exist|not exist|"
    r"mailbox unavailable|mailbox not found|invalid recipient|invalid mailbox|unknown recipient|recipient unknown|"
    r"address rejected|recipient rejected|not found|no mailbox|unrouteable address|undeliverable address|"
    r"account (is )?disabled|disabled|unknown address|not our customer|bad destination mailbox|"
    r"the email account that you tried to reach does not exist|recipient address rejected|"
    r"\b5\.1\.1\b|\b5\.1\.10\b|\b5\.1\.0\b|\b5\.1\.3\b|\b5\.1\.6\b|\b5\.4\.1\b",
    re.I,
)
_BLOCKED = re.compile(
    r"blocklist|block list|blacklist|spamhaus|barracuda|sorbs|spamcop|dnsbl|rbl|policy|reputation|"
    r"client host rejected|client host .*blocked|access denied|not allowed|relay(ing)? (access )?denied|relay not permitted|"
    r"spam|blocked|too many|rate limit|throttl|try again later|service unavailable|"
    r"ip .*(rejected|blocked|listed)|listed at|reverse dns|ptr|helo|greylist|grey-list|"
    r"\b5\.7\.\d+\b|\b4\.7\.\d+\b|unverified address|sender (address )?rejected|authentication required",
    re.I,
)


def classify(code: int | None, message: str = "") -> str:
    msg = message or ""
    if code is None:
        return "unknown"
    if code in (250, 251, 252) and code != 252:
        return "valid"
    if code == 252:
        # "cannot VRFY user, but will accept message": says nothing about the mailbox
        return "unknown"
    if 400 <= code < 500:
        return "unknown"  # greylisting / temporary trouble
    if code >= 500:
        if _BLOCKED.search(msg) and not _USER_UNKNOWN.search(msg):
            return "blocked"
        if code in (550, 551, 553) and _USER_UNKNOWN.search(msg):
            return "invalid"
        if code == 550 and re.search(r"\b5\.1\.\d+\b", msg):
            return "invalid"
        if _BLOCKED.search(msg):
            return "blocked"
        return "unknown"
    return "unknown"
