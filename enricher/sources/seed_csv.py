"""My existing company/contact sheet (read-only). Companies become seeds; known work emails become
email-pattern evidence for their domain (they are NOT re-exported: the sender already has them).
The email domain is only a *hint* for the company domain (notes.seed_domain); college/government and
free-mail addresses give no hint at all."""
from __future__ import annotations

import csv
import logging
from pathlib import Path

import yaml
from rapidfuzz import fuzz

from ..config import ROOT
from ..extract.emails import email_domain, is_academic_or_gov, is_free_mail, is_generic
from ..net.denylist import registrable_domain
from . import DiscoveredCompany

log = logging.getLogger("enricher.seed")

CANON = {
    "company": ["company", "company name", "organisation", "organization", "startup", "employer"],
    "name": ["name", "contact", "contact name", "person", "full name"],
    "email": ["email", "e-mail", "mail", "contact email", "work email"],
    "website": ["website", "domain", "url", "site", "web"],
    "title": ["title", "role", "designation", "position"],
}


def guess_mapping(headers: list[str]) -> tuple[dict[str, str], list[str]]:
    """(mapping canonical->header, unmapped headers)."""
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for canon, aliases in CANON.items():
        best, best_score = None, 0
        for h in headers:
            if h in used:
                continue
            hl = h.strip().lower().lstrip("﻿")
            score = max(fuzz.ratio(hl, a) for a in aliases)
            if hl in aliases:
                score = 100
            if score > best_score:
                best, best_score = h, score
        if best and best_score >= 85:
            mapping[canon] = best
            used.add(best)
    unmapped = [h for h in headers if h not in used and h.strip()]
    return mapping, unmapped


def load_mapping(path: Path) -> dict[str, str] | None:
    if path.exists():
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return {k: str(v) for k, v in data.items() if v}
    return None


def read_seed(csv_path: Path, mapping_path: Path | None = None) -> tuple[list[DiscoveredCompany], dict]:
    """Returns (companies, report). Never writes to the sheet."""
    report = {"rows": 0, "companies": 0, "emails": 0, "skipped_rows": 0, "mapping": {}, "unmapped_columns": []}
    if not csv_path.exists():
        report["error"] = f"{csv_path} not found"
        return [], report
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        headers = [h for h in (reader.fieldnames or []) if h is not None]
        mapping = (load_mapping(mapping_path) if mapping_path else None) or {}
        guessed, unmapped = guess_mapping(headers)
        for k, v in guessed.items():
            mapping.setdefault(k, v)
        report["mapping"] = mapping
        report["unmapped_columns"] = [h for h in headers if h not in mapping.values() and h.strip()]
        if "company" not in mapping:
            report["error"] = f"no company column found in {headers}"
            return [], report
        by_company: dict[str, DiscoveredCompany] = {}
        for row in reader:
            report["rows"] += 1
            company = (row.get(mapping["company"]) or "").strip()
            if not company:
                report["skipped_rows"] += 1
                continue
            name = (row.get(mapping.get("name", ""), "") or "").strip() if "name" in mapping else ""
            email = (row.get(mapping.get("email", ""), "") or "").strip().lower() if "email" in mapping else ""
            email = email.split(",")[0].split(";")[0].strip()
            website = (row.get(mapping.get("website", ""), "") or "").strip() if "website" in mapping else ""
            title = (row.get(mapping.get("title", ""), "") or "").strip() if "title" in mapping else ""
            key = company.lower()
            dc = by_company.get(key)
            if dc is None:
                dc = DiscoveredCompany(name=company, source="seed_csv", source_url=f"file://{csv_path.name}", website=website or None)
                by_company[key] = dc
                report["companies"] += 1
            if email and "@" in email and not is_free_mail(email) and not is_academic_or_gov(email):
                dom = registrable_domain(email_domain(email))
                if dom:
                    # a hint only: a contact's work domain usually is the company's, but sheets are messy,
                    # so resolve_domain still has to confirm it against the homepage
                    dc.notes.setdefault("seed_domain", dom)
                    dc.known_emails.append({"email": email, "full_name": name or None, "source_url": dc.source_url,
                                            "kind": "generic" if is_generic(email) else "personal"})
                    report["emails"] += 1
                    if name and title:
                        dc.people_hints.append({"full_name": name, "title": title, "source_url": dc.source_url})
    return list(by_company.values()), report


def seed_path(settings) -> Path:
    p = Path(settings.sources.seed_csv)
    return p if p.is_absolute() else ROOT / p


def mapping_path(settings) -> Path:
    p = Path(settings.sources.seed_mapping)
    return p if p.is_absolute() else ROOT / p
