"""The proof ladder: every contact gets an evidence level, and only L1-L4 are ever exported.

  L1 published         the address is on the company's own page / an HN post (person or hiring inbox)
  L2 delivered         my tracker sent to this exact address and it did not bounce
  L3 pattern-proven    the domain's format is backed by >= proof.min_examples named examples that agree
                       (tracker-delivered examples count double), the address follows it, MX exists,
                       and no address in that format has bounced there without one being delivered
  L4 verified          SMTP RCPT accepted on a domain that rejects random addresses (only when port 25 works)
  L5 likely            some evidence, not enough (1-2 examples, conflicting examples, sheet address off-pattern)
  L6 guess             generic priors only

Everything here reads the tracker DB read-only; nothing is ever sent."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from ..config import Settings
from ..db import now_iso
from ..extract.emails import email_domain, is_free_mail
from ..extract.names import TEMPLATES, apply_template, parse_name
from ..net.denylist import registrable_domain

log = logging.getLogger("enricher.proof")

READY_LEVELS = ("L1", "L2", "L3", "L4")
LEVEL_NAMES = {"L1": "published", "L2": "delivered", "L3": "pattern-proven", "L4": "smtp-verified", "L5": "likely", "L6": "guess"}

# tracker delivery states (tracker/delivery.py) that say the ADDRESS does not exist
INVALID_DELIVERY = ("bounced_not_found", "bounced_unreachable")
SENT_STATUSES = ("email_sent", "followup_sent", "replied", "interested", "interviewing", "offer", "dead_end")


# ---------------------------------------------------------------------------------------------
# delivery history from the tracker
# ---------------------------------------------------------------------------------------------
async def refresh_delivered(ctx) -> set[str]:
    """Copy delivered / bounced addresses from data/outreach.db into `delivered`. Returns changed domains."""
    from ..export.sender_adapter import SenderAdapter

    adapter = SenderAdapter(ctx.settings)
    records = adapter.delivery_records(ctx.settings.proof.delivered_after_hours)
    changed: set[str] = set()
    ts = now_iso()
    for rec in records:
        email = rec["email"]
        if is_free_mail(email):
            continue
        dom = registrable_domain(email_domain(email))
        row = await ctx.db.fetchone("SELECT state FROM delivered WHERE email=?", (email,))
        if row and row["state"] == rec["state"]:
            continue
        await ctx.db.execute(
            "INSERT INTO delivered(email,domain,full_name,sent_at,state,checked_at) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(email) DO UPDATE SET state=excluded.state, full_name=COALESCE(excluded.full_name, delivered.full_name), "
            "sent_at=excluded.sent_at, checked_at=excluded.checked_at",
            (email, dom, rec.get("name"), rec.get("sent_at"), rec["state"], ts))
        changed.add(dom)
    return changed


# ---------------------------------------------------------------------------------------------
# domain evidence
# ---------------------------------------------------------------------------------------------
@dataclass
class DomainEvidence:
    domain: str
    pattern: str | None = None
    agreement: float = 0.0
    examples: float = 0.0          # weighted named examples explained by `pattern`
    usable: int = 0                # named examples seen (any template)
    delivered: int = 0             # delivered addresses following `pattern`
    bounced: int = 0               # bounced (address-not-found) addresses following `pattern`
    proven: bool = False
    confirmed: bool = False        # at least one delivered address follows the pattern
    reason: str = ""
    per_template: dict = field(default_factory=dict)


def _template_of(email: str, full_name: str | None) -> str | None:
    if not full_name:
        return None
    name = parse_name(full_name)
    if not name.ok:
        return None
    local = email.split("@", 1)[0].lower()
    hits = [t for t in TEMPLATES if apply_template(t, name) == local]
    if not hits:
        return None
    return sorted(hits, key=lambda t: (-len(t), TEMPLATES.index(t)))[0]


async def domain_evidence(ctx, domain: str) -> DomainEvidence:
    cfg = ctx.settings.proof
    ev = DomainEvidence(domain)
    weights: dict[str, float] = {}
    delivered: dict[str, int] = {}
    bounced: dict[str, int] = {}
    seen: set[str] = set()
    total = 0.0
    for r in await ctx.db.fetchall("SELECT email, full_name, state FROM delivered WHERE domain=?", (domain,)):
        t = _template_of(r["email"], r["full_name"])
        if not t:
            continue
        seen.add(r["email"])
        if r["state"] == "delivered":
            w = 2.0 if cfg.delivered_counts_double else 1.0
            weights[t] = weights.get(t, 0) + w
            delivered[t] = delivered.get(t, 0) + 1
            total += w
            ev.usable += 1
        elif r["state"] == "bounced":
            bounced[t] = bounced.get(t, 0) + 1
    for r in await ctx.db.fetchall("SELECT email, full_name FROM known_emails WHERE domain=? AND kind='personal' AND full_name IS NOT NULL", (domain,)):
        if r["email"] in seen:
            continue
        t = _template_of(r["email"], r["full_name"])
        if not t:
            if parse_name(r["full_name"]).ok:
                total += 1.0  # a named address that fits no template still dilutes agreement
                ev.usable += 1
            continue
        seen.add(r["email"])
        weights[t] = weights.get(t, 0) + 1.0
        total += 1.0
        ev.usable += 1
    ev.per_template = {t: {"w": weights.get(t, 0), "delivered": delivered.get(t, 0), "bounced": bounced.get(t, 0)}
                       for t in set(weights) | set(bounced)}
    if not weights:
        ev.reason = "no named examples"
        return ev
    best = max(weights.values())
    cands = [t for t, w in weights.items() if w == best]
    ev.pattern = sorted(cands, key=lambda t: (-len(t), TEMPLATES.index(t)))[0]
    ev.examples = best
    ev.agreement = round(best / total, 3) if total else 0.0
    ev.delivered = delivered.get(ev.pattern, 0)
    ev.bounced = bounced.get(ev.pattern, 0)
    ev.confirmed = ev.delivered >= 1
    if ev.bounced > ev.delivered:
        ev.reason = f"{ev.bounced} bounced vs {ev.delivered} delivered in this format"
    elif ev.examples < cfg.min_examples:
        ev.reason = f"only {ev.examples:g} example(s) (need {cfg.min_examples})"
    elif ev.agreement < cfg.min_agreement:
        ev.reason = f"examples disagree ({ev.agreement:.0%} follow {ev.pattern})"
    else:
        ev.proven = True
        ev.reason = f"{ev.examples:g} examples, {ev.agreement:.0%} agree, {ev.delivered} delivered"
    return ev


async def store_evidence(ctx, ev: DomainEvidence) -> bool:
    """Persist into email_patterns. Returns True if the verdict changed (callers then re-check contacts)."""
    from ..db import dumps

    row = await ctx.db.fetchone("SELECT pattern, examples, confirmed, bad_pattern, confidence FROM email_patterns WHERE domain=?", (ev.domain,))
    bad = ev.pattern if (ev.pattern and ev.bounced > ev.delivered) else None
    ts = now_iso()
    await ctx.db.execute(
        "INSERT INTO email_patterns(domain,pattern,confidence,examples,delivered,confirmed,bad_pattern,evidence,last_checked,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(domain) DO UPDATE SET pattern=excluded.pattern, confidence=excluded.confidence, "
        "examples=excluded.examples, delivered=excluded.delivered, confirmed=excluded.confirmed, bad_pattern=excluded.bad_pattern, "
        "evidence=excluded.evidence, last_checked=excluded.last_checked, updated_at=excluded.updated_at",
        (ev.domain, ev.pattern, ev.agreement, int(round(ev.examples)), ev.delivered, 1 if ev.confirmed else 0, bad,
         dumps({"reason": ev.reason, "proven": ev.proven, "per_template": ev.per_template}), ts, ts, ts))
    if not row:
        return True
    return (row["pattern"] != ev.pattern or (row["confirmed"] or 0) != (1 if ev.confirmed else 0) or row["bad_pattern"] != bad
            or (row["examples"] or 0) != int(round(ev.examples)))


# ---------------------------------------------------------------------------------------------
# per-contact assessment
# ---------------------------------------------------------------------------------------------
@dataclass
class Assessment:
    level: str
    state: str          # ready | parked | invalid
    detail: str
    verify_result: str  # valid | invalid | catch_all | unknown | blocked | not_probed


def _state(level: str) -> str:
    return "ready" if level in READY_LEVELS else "parked"


async def assess(ctx, contact: dict, person: dict | None) -> Assessment:
    """Decide the evidence level for one contact. May SMTP-probe (only when port 25 is usable)."""
    from .disposable import is_disposable
    from .syntax import check_syntax

    email = contact["email"]
    ok, norm, why = check_syntax(email)
    if not ok:
        return Assessment("L6", "invalid", f"syntax: {why}", "invalid")
    if is_disposable(norm):
        return Assessment("L6", "invalid", "disposable domain", "invalid")
    if is_free_mail(norm) and contact["origin"] != "published":
        return Assessment("L6", "invalid", "personal free-mail address: never used", "invalid")
    domain = registrable_domain(email_domain(norm))
    host_domain = email_domain(norm)

    # tracker history for this exact address
    d = await ctx.db.fetchone("SELECT state FROM delivered WHERE email=?", (norm,))
    if d and d["state"] == "bounced":
        return Assessment("L6", "invalid", "bounced when my tracker sent to it", "invalid")

    mx, info = await ctx.verifier.domain_info(host_domain)
    if mx is None or mx.status == "none":
        return Assessment("L6", "invalid", f"domain accepts no mail ({getattr(mx, 'error', '') or 'no MX/A'})", "invalid")
    mx_ok = mx.status == "ok"

    # L4: real SMTP proof when the network allows it
    smtp_note = ""
    verify_result = "not_probed"
    if mx_ok and await ctx.verifier.smtp_available():
        from .smtp_probe import RateLimited

        try:
            v = await ctx.verifier.verify_address(norm, origin="pattern_guess")
            verify_result = v.result
            if v.result == "valid":
                return Assessment("L4", "ready", f"SMTP accepted ({v.detail})", "valid")
            if v.result == "invalid":
                return Assessment("L6", "invalid", f"SMTP: mailbox does not exist ({v.detail})", "invalid")
            smtp_note = f"; SMTP {v.result}: {v.detail[:80]}"
        except RateLimited:
            raise
        except Exception as exc:  # probing trouble never decides a contact
            smtp_note = f"; SMTP error {type(exc).__name__}"

    if d and d["state"] == "delivered":
        return Assessment("L2", "ready", "delivered earlier by my tracker without a bounce" + smtp_note, verify_result)
    if contact["origin"] == "published" and mx_ok:
        return Assessment("L1", "ready", f"published at {contact.get('origin_url') or 'source'}" + smtp_note, verify_result)

    ev = await domain_evidence(ctx, domain)
    name = person["full_name"] if person else None
    follows = bool(ev.pattern and name and _template_of(norm, name) == ev.pattern)
    if contact["contact_type"] == "published_generic":
        return Assessment("L5" if mx_ok else "L6", "parked", "guessed hiring inbox (not published)" + smtp_note, verify_result)
    if not mx_ok:
        return Assessment("L5", "parked", "no MX record (A-record only)" + smtp_note, verify_result)
    if ev.proven and follows:
        return Assessment("L3", "ready", f"format {ev.pattern}: {ev.reason}" + smtp_note, verify_result)
    if ev.pattern and follows:
        return Assessment("L5", "parked", f"format {ev.pattern} not proven yet: {ev.reason}" + smtp_note, verify_result)
    if contact["origin"] == "seed_db":
        why = f"listed in my sheet; domain format {ev.pattern or 'unknown'} ({ev.reason})"
        return Assessment("L5", "parked", why + smtp_note, verify_result)
    if ev.pattern:
        return Assessment("L5", "parked", f"does not follow the domain format {ev.pattern}" + smtp_note, verify_result)
    return Assessment("L6", "parked", "no examples at this domain: generic guess" + smtp_note, verify_result)
