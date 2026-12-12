"""What happened to each email: delivered, bounced (and why), blocked by the company's filter, delayed.

Bounce notices (Gmail's mailer-daemon, Office 365 "Undeliverable", ...) are classified with plain
rules on their text and SMTP code, no AI needed. Any final bounce, including a company firewall /
mail filter block, marks the contact `bounced`, so it is never emailed again.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from . import config, db

LABELS = {
    "not_found": "Address doesn't exist",
    "blocked": "Blocked by company firewall / mail filter",
    "unreachable": "Company mail server unreachable",
    "mailbox_full": "Recipient's inbox is full",
    "other": "Bounced (other reason)",
}

# statuses that mean "never emailed": the emailer's null and the contact finder's hold markers
NOT_SENT_STATUSES = ("null", "wait_canary", "withdrawn")

_TEMP = re.compile(r"delivery incomplete|\(delay\)|will retry|temporary problem", re.I)
_GONE = re.compile(r"no longer (belongs|with|employed)|has left|left the (company|organi[sz]ation)", re.I)
_BLOCKED = re.compile(
    r"\b5\.4\.1\b|access denied|\b5\.7\.\d+|message blocked|blocked by|mail flow rule|policy|prohibited|"
    r"rejected by|message rejected|spam|blacklist|blocklist|not authori[sz]ed|unauthenticated|firewall",
    re.I,
)
_NOT_FOUND = re.compile(
    r"address not found|\b5\.1\.(1|10)\b|nosuchuser|does not exist|doesn't exist|wasn't found at|recipient unknown|"
    r"unknown user|user unknown|no such user|mailbox (is )?(disabled|unavailable|not found)|\b5\.2\.1\b|invalid recipient|"
    r"may not exist|account (has been )?(disabled|deactivated)|address rejected",
    re.I,
)
_UNREACHABLE = re.compile(r"did not accept our requests to connect|timed out|dns|domain not found|\b5\.4\.(4|3|7)\b|unrouteable|no mx", re.I)
_FULL = re.compile(r"out of storage|quota|mailbox full|inbox is full|\b[45]\.2\.2\b", re.I)
_CODE = re.compile(r"\b([45]\d\d[ -][45]\.\d{1,3}\.\d{1,3})\b")
_RESPONSE = re.compile(r"(?:The response (?:from the remote server |from the recipient enterprise administrator )?was:)\s*(.{10,240}?)(?:For more information|Learn more|\[|$)", re.I | re.S)


def classify(subject: str, body: str) -> tuple[str, bool, str]:
    """-> (kind, final, detail). final=False for 'Gmail will retry' delay notices."""
    text = f"{subject or ''}\n{body or ''}"
    flat = re.sub(r"\s+", " ", text)
    m = _RESPONSE.search(flat)
    detail = m.group(1).strip() if m else ""
    if not detail:
        code = _CODE.search(flat)
        detail = code.group(1) if code else flat[:200]
    final = not _TEMP.search(flat)
    if _GONE.search(flat):
        kind = "not_found"
    elif _BLOCKED.search(flat) and not _FULL.search(flat):
        kind = "blocked"
    elif _NOT_FOUND.search(flat):
        kind = "not_found"
    elif _FULL.search(flat):
        kind = "mailbox_full"
    elif _UNREACHABLE.search(flat):
        kind = "unreachable"
    else:
        kind = "other"
    return kind, final, detail[:300]


def classify_new(con) -> int:
    rows = con.execute(
        "SELECT msgid, subject, body FROM messages WHERE direction='bounce' AND has_body=1 AND bounce_kind IS NULL"
    ).fetchall()
    for r in rows:
        kind, final, detail = classify(r["subject"], r["body"])
        con.execute(
            "UPDATE messages SET bounce_kind=?, bounce_final=?, bounce_detail=?, analyzed=1 WHERE msgid=?",
            (kind, 1 if final else 0, detail, r["msgid"]),
        )
    return len(rows)


def refresh(con) -> list[str]:
    """Recompute every contact's delivery state. Returns contacts that should now be marked bounced."""
    per: dict[str, dict] = {}
    for m in con.execute(
        "SELECT contact_email, direction, date, bounce_kind, bounce_final, bounce_detail FROM messages ORDER BY date"
    ):
        p = per.setdefault(m["contact_email"], {"out": 0, "in": 0, "final": None, "delay": None, "last_out": None})
        if m["direction"] == "out":
            p["out"] += 1
            p["last_out"] = m["date"]
        elif m["direction"] == "in":
            p["in"] += 1
        elif m["bounce_final"]:
            p["final"] = m
        elif m["bounce_kind"]:
            p["delay"] = m

    stale = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    updates, to_bounce = [], []
    for c in con.execute("SELECT email, status, status_source, category, summary FROM contacts"):
        p = per.get(c["email"])
        if c["category"] == "bounce":
            # the "reply" was the company server's own delivery failure notice
            updates.append(("bounced_other", c["summary"] or "", c["email"]))
            continue
        if p is None:
            # the finder's hold markers (wait_canary / withdrawn) are not sends
            state, detail = ("not_sent", "") if c["status"] in NOT_SENT_STATUSES else ("sent_unseen", "")
        elif p["in"]:
            state, detail = "replied", ""
        elif p["final"] is not None:
            kind = p["final"]["bounce_kind"]
            state, detail = f"bounced_{kind}", p["final"]["bounce_detail"] or ""
            if c["status"] in ("null", "email_sent", "followup_sent") and c["status_source"] != "manual":
                to_bounce.append(c["email"])
        elif p["delay"] is not None and (p["delay"]["date"] or "") > stale:
            state, detail = "delayed", f"{LABELS.get(p['delay']['bounce_kind'], '')}: {p['delay']['bounce_detail'] or ''}"
        elif p["out"]:
            state, detail = "delivered", ""
        else:
            state, detail = ("not_sent", "") if c["status"] in NOT_SENT_STATUSES else ("sent_unseen", "")
        updates.append((state, detail, c["email"]))
    con.executemany("UPDATE contacts SET delivery=?, delivery_detail=? WHERE email=?", updates)
    return to_bounce


STATE_LABELS = {
    "not_sent": "Not emailed yet",
    "sent_unseen": "Marked sent, not found in Gmail",
    "delivered": "Delivered (no bounce)",
    "delayed": "Delayed, Gmail still retrying",
    "replied": "Replied",
    **{f"bounced_{k}": v for k, v in LABELS.items()},
}
