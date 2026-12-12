"""Company_contacts.csv (read-only): companies to enrich + the people already listed for them.

Per company:
- every row with a name becomes a person (title = Position), source_url = "sheet:<file>#row=N";
- a work email counts as evidence only when its username matches the person's name under one of the
  email templates (aggregator junk like a Qualcomm address listed for a 7-Eleven person is ignored);
- the company domain is the majority domain of those name-matched addresses: 2+ votes -> trusted,
  1 vote -> a hint that still has to pass the homepage check;
- free-mail / college addresses are never evidence and never exported; LinkedIn URLs are ignored.
All companies in this sheet are wanted (no India filter, no score cut-off)."""
from __future__ import annotations

import csv
import re
from collections import Counter, defaultdict
from pathlib import Path

from ..config import ROOT
from ..extract.emails import email_domain, is_academic_or_gov, is_free_mail, is_generic
from ..extract.names import TEMPLATES, apply_template, parse_name
from ..net.denylist import registrable_domain
from . import DiscoveredCompany

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
COLS = {"company": ("company name", "company"), "name": ("name",), "position": ("position", "title", "designation", "role"),
        "email": ("email", "emails", "e-mail")}


def _find_cols(header: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for key, aliases in COLS.items():
        for i, h in enumerate(header):
            if h.strip().lower().lstrip("﻿") in aliases:
                out[key] = i
                break
    return out


def matched_template(email: str, full_name: str) -> str | None:
    """Template that turns the person's name into this address. Tolerates one typo in the sheet's
    spelling of the name (Sindhiwani vs sumit.sindhwani@) for usernames of 8+ characters."""
    from rapidfuzz.distance import Levenshtein

    name = parse_name(full_name)
    if not name.ok:
        return None
    local = email.split("@", 1)[0].lower()
    for t in TEMPLATES:
        if apply_template(t, name) == local:
            return t
    if len(local) >= 8:
        for t in TEMPLATES:
            cand = apply_template(t, name)
            if cand and len(cand) >= 8 and cand[0] == local[0] and Levenshtein.distance(cand, local) <= 1:
                return t
    return None


def display_name(raw: str) -> str:
    """'SHREE LANGOTE' -> 'Shree Langote' (keeps mixed-case names as written)."""
    raw = re.sub(r"\s+", " ", (raw or "").strip())
    if raw and (raw.isupper() or raw.islower()):
        return " ".join(w.capitalize() if len(w) > 2 or "." not in w else w.upper() for w in raw.split())
    return raw


def read_contacts_sheet(path: Path) -> tuple[list[DiscoveredCompany], dict]:
    rep = {"rows": 0, "companies": 0, "people": 0, "name_matched_emails": 0, "unmatched_work_emails": 0,
           "free_mail_only": 0, "trusted_domains": 0, "hint_domains": 0, "no_domain": 0}
    if not path.exists():
        rep["error"] = f"{path} not found"
        return [], rep
    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
        rows = list(csv.reader(fh))
    if not rows:
        return [], rep
    cols = _find_cols(rows[0])
    if "company" not in cols or "name" not in cols:
        rep["error"] = f"need Company Name and Name columns, got {rows[0][:6]}"
        return [], rep
    groups: dict[str, list[tuple[int, list[str]]]] = defaultdict(list)
    names: dict[str, str] = {}
    for n, r in enumerate(rows[1:], start=2):  # row 1 is the header
        rep["rows"] += 1
        comp = (r[cols["company"]] if len(r) > cols["company"] else "").strip()
        if not comp:
            continue
        key = re.sub(r"\s+", " ", comp.lower())
        names.setdefault(key, comp)
        groups[key].append((n, r))
    src = f"sheet:{path.name}"
    out: list[DiscoveredCompany] = []
    for key, items in groups.items():
        votes: Counter[str] = Counter()
        persons = []
        for n, r in items:
            get = lambda k: (r[cols[k]] if k in cols and len(r) > cols[k] else "").strip()  # noqa: E731
            name = get("name")
            emails = [e.lower() for e in EMAIL_RE.findall(get("email"))]
            work = [e for e in emails if not is_free_mail(e) and not is_academic_or_gov(e)]
            if emails and not work:
                rep["free_mail_only"] += 1
            matched = []
            for e in work:
                t = matched_template(e, name) if name else None
                if t:
                    matched.append((e, t))
                    votes[registrable_domain(email_domain(e))] += 1
                    rep["name_matched_emails"] += 1
                elif is_generic(e):
                    matched.append((e, "generic"))
                else:
                    rep["unmatched_work_emails"] += 1
            if name and parse_name(name).ok:
                persons.append({"row": n, "full_name": display_name(name), "title": get("position"), "matched": matched})
        dc = DiscoveredCompany(name=names[key], source="contacts_sheet", source_url=src, notes={"wanted": True})
        if votes:
            from ..resolve.domain import domain_relates

            top, nvotes = votes.most_common(1)[0]
            tie = len(votes) > 1 and votes.most_common(2)[1][1] == nvotes
            agree = nvotes / sum(votes.values())
            people_votes = len({p["full_name"] for p in persons if any(registrable_domain(email_domain(e)) == top and t != "generic" for e, t in p["matched"])})
            relates = domain_relates(names[key], top) >= 60
            # trusted: the domain looks like the company's own name, or 3+ different people agree on it;
            # otherwise (often a previous employer of the listed people) it is only a hint for the homepage check
            if not tie and ((nvotes >= 2 and relates) or (people_votes >= 3 and agree >= 0.8)):
                dc.domain = top
                rep["trusted_domains"] += 1
            else:
                dc.notes["seed_domain"] = top
                rep["hint_domains"] += 1
            dc.notes["seed_votes"] = people_votes
            dc.notes["seed_agree"] = round(agree, 2)
        else:
            rep["no_domain"] += 1
        dom = dc.domain or dc.notes.get("seed_domain")
        for p in persons:
            row_url = f"{src}#row={p['row']}"
            sheet_email = None
            for e, t in p["matched"]:
                if dom and registrable_domain(email_domain(e)) == dom:
                    if t == "generic":
                        dc.known_emails.append({"email": e, "full_name": None, "source_url": row_url, "kind": "generic"})
                    else:
                        sheet_email = sheet_email or e
                        dc.known_emails.append({"email": e, "full_name": p["full_name"], "source_url": row_url, "kind": "personal"})
            dc.people_hints.append({"full_name": p["full_name"], "title": p["title"] or None, "source_url": row_url,
                                    "sheet_email": sheet_email, "origin": "sheet"})
            rep["people"] += 1
        out.append(dc)
        rep["companies"] += 1
    return out, rep


def sheet_path(settings) -> Path:
    p = Path(settings.sources.contacts_sheet)
    return p if p.is_absolute() else ROOT / p
