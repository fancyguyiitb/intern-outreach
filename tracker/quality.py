"""How many of the addresses I emailed were real: per sheet, per week, per proof level (finder list).

Every contacted address lands in exactly one bucket (from contacts.delivery, see delivery.py):
  good          delivered (no bounce after SETTLE_DAYS) or replied: the address exists
  bad_address   bounced "address doesn't exist" or "mail server unreachable": the scraped address was wrong
  blocked       bounced by the company's firewall / mail filter: says nothing about the address itself
  other         inbox full / other bounce reasons
  pending       sent less than SETTLE_DAYS ago (a bounce can still arrive), or Gmail is still retrying
  unknown       marked sent in the sheet but not found in Gmail
address accuracy = good / (good + bad_address)      <- quality of the scraped list
delivery rate    = good / (good + bad_address + blocked + other)"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from . import db

SETTLE_DAYS = 3
BUCKETS = ("good", "bad_address", "blocked", "other", "pending", "unknown")


def bucket(delivery: str | None, sent_at: str | None, now: datetime) -> str | None:
    d = delivery or ""
    if d in ("not_sent", ""):
        return None
    if d == "replied":
        return "good"
    if d in ("bounced_not_found", "bounced_unreachable"):
        return "bad_address"
    if d == "bounced_blocked":
        return "blocked"
    if d.startswith("bounced"):
        return "other"
    if d == "delayed":
        return "pending"
    if d == "sent_unseen":
        # sent by the app but not seen in Gmail yet: recent -> waiting for the next sync, old -> unknown
        try:
            t = datetime.fromisoformat((sent_at or "").replace("Z", "+00:00"))
            if t.tzinfo is None:
                t = t.replace(tzinfo=timezone.utc)
            if now - t < timedelta(days=SETTLE_DAYS):
                return "pending"
        except ValueError:
            pass
        return "unknown"
    if d == "delivered":
        try:
            t = datetime.fromisoformat((sent_at or "").replace("Z", "+00:00"))
            if t.tzinfo is None:
                t = t.replace(tzinfo=timezone.utc)
            if now - t < timedelta(days=SETTLE_DAYS):
                return "pending"
        except ValueError:
            pass
        return "good"
    return None


def _empty() -> dict:
    return {k: 0 for k in BUCKETS} | {"sent": 0}


def _finish(row: dict) -> dict:
    settled_addr = row["good"] + row["bad_address"]
    settled_all = settled_addr + row["blocked"] + row["other"]
    row["accuracy"] = round(row["good"] / settled_addr, 4) if settled_addr else None
    row["delivery_rate"] = round(row["good"] / settled_all, 4) if settled_all else None
    row["settled"] = settled_all
    return row


def _week(iso: str | None) -> str | None:
    try:
        t = datetime.fromisoformat((iso or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return (t - timedelta(days=t.weekday())).date().isoformat()


def email_quality() -> dict:
    now = datetime.now(timezone.utc)
    overall = _empty()
    by_sheet: dict[str, dict] = {}
    weekly: dict[str, dict] = {}
    domains: dict[str, dict] = {}
    finder_rows: list[tuple[str, str]] = []  # (email, bucket) for the finder's own list
    with db.connect() as con:
        cols = {r["name"] for r in con.execute("PRAGMA table_info(contacts)")}
        if "delivery" not in cols:
            return {"settle_days": SETTLE_DAYS, "overall": _finish(overall), "by_sheet": [], "weekly": [], "by_level": [], "by_origin": [], "worst_domains": []}
        # the app's own send log: covers emails sent since the last Gmail sync
        app_sent = {r[0]: r[1] for r in con.execute("SELECT lower(contact_email), MAX(sent_at) FROM sent_emails WHERE mode='live' GROUP BY 1")}
        for r in con.execute("SELECT email, sheet, delivery, status, first_sent_at, last_sent_at FROM contacts "
                             "WHERE status NOT IN ('null','wait_canary','withdrawn') OR delivery NOT IN ('not_sent')"):
            if r["status"] in ("wait_canary", "withdrawn") and r["delivery"] in ("not_sent", "sent_unseen", None):
                continue
            delivery = r["delivery"]
            # the FIRST email decides whether the address is real (a recent follow-up must not reset the clock)
            sent_at = r["first_sent_at"] or r["last_sent_at"] or app_sent.get((r["email"] or "").lower())
            if delivery in (None, "not_sent") and (r["email"] or "").lower() in app_sent:
                delivery = "sent_unseen"   # sent by the app, Gmail sync has not seen it yet
            b = bucket(delivery, sent_at, now)
            if b is None:
                continue
            for row in (overall, by_sheet.setdefault(r["sheet"] or "(none)", _empty())):
                row[b] += 1
                row["sent"] += 1
            wk = _week(r["first_sent_at"])
            if wk:
                w = weekly.setdefault(wk, _empty())
                w[b] += 1
                w["sent"] += 1
            dom = (r["email"] or "").rsplit("@", 1)[-1]
            dd = domains.setdefault(dom, _empty())
            dd[b] += 1
            dd["sent"] += 1
            if (r["sheet"] or "") == "Enriched_Contacts":
                finder_rows.append((r["email"], b))
    by_level, by_origin = _finder_breakdown(finder_rows)
    worst = sorted(((d, v) for d, v in domains.items() if v["bad_address"]), key=lambda x: (-x[1]["bad_address"], x[0]))[:10]
    return {
        "settle_days": SETTLE_DAYS,
        "overall": _finish(overall),
        "by_sheet": sorted((_finish({"sheet": k, **v}) for k, v in by_sheet.items()), key=lambda x: -x["sent"]),
        "weekly": [_finish({"week": k, **v}) for k, v in sorted(weekly.items())][-16:],
        "by_level": by_level,
        "by_origin": by_origin,
        "worst_domains": [_finish({"domain": d, **v}) for d, v in worst],
    }


LEVEL_NAMES = {"L1": "L1 published", "L2": "L2 delivered before", "L3": "L3 format proven", "L4": "L4 SMTP verified"}
ORIGIN_NAMES = {"pattern_guess": "Built from the company's format", "seed_db": "From my contacts sheet",
                "published": "Published on the company site", "hunter": "Verified by a service"}


def _finder_breakdown(rows: list[tuple[str, str]]) -> tuple[list[dict], list[dict]]:
    """Split the finder list's results by proof level and by where the address came from (finder DB)."""
    if not rows:
        return [], []
    from . import enricher_bridge as fb

    con = fb.connect()
    if con is None:
        return [], []
    try:
        info: dict[str, tuple[str, str, int]] = {}
        emails = [e for e, _ in rows]
        for i in range(0, len(emails), 500):
            part = emails[i:i + 500]
            for r in con.execute(f"SELECT email, evidence_level, origin, pattern FROM contacts WHERE email IN ({','.join('?' * len(part))})", part):
                info[r["email"]] = (r["evidence_level"] or "?", r["origin"] or "?", r["pattern"] or "")
        # how many named examples the domain's format had (the L3 bar can be as low as 1)
        examples = {r["domain"]: r["examples"] or 0 for r in con.execute("SELECT domain, examples FROM email_patterns")}
    finally:
        con.close()
    levels: dict[str, dict] = {}
    origins: dict[str, dict] = {}
    for email, b in rows:
        lvl, origin, _pattern = info.get(email, ("?", "?", ""))
        key = lvl
        if lvl == "L3":
            n = examples.get(email.rsplit("@", 1)[-1], 0)
            key = "L3 (1–2 examples)" if n < 3 else "L3 (3+ examples)"
        for bucket_map, k in ((levels, key), (origins, origin)):
            row = bucket_map.setdefault(k, _empty())
            row[b] += 1
            row["sent"] += 1
    lv = [_finish({"key": k, "name": LEVEL_NAMES.get(k, k), **v}) for k, v in sorted(levels.items())]
    og = [_finish({"key": k, "name": ORIGIN_NAMES.get(k, k), **v}) for k, v in sorted(origins.items(), key=lambda x: -x[1]["sent"])]
    return lv, og
