"""Candidate profile: built once from resume.pdf, confirmed by the user, saved to data/profile.json."""
from __future__ import annotations

import json
import re

from . import config, llm

FIELDS = [
    ("first_name", "First name"),
    ("last_name", "Last name"),
    ("email", "Email"),
    ("phone", "Phone, with country code"),
    ("city", "Current city"),
    ("state", "State / region"),
    ("country", "Current country"),
    ("linkedin", "LinkedIn URL"),
    ("github", "GitHub URL"),
    ("website", "Personal website / portfolio (blank if none)"),
    ("university", "University"),
    ("degree", "Degree"),
    ("major", "Major / discipline"),
    ("grad_month", "Graduation month (e.g. May)"),
    ("grad_year", "Graduation year"),
    ("gpa", "GPA / CPI"),
    ("gpa_scale", "GPA scale (e.g. 10 or 4)"),
]

HEADINGS = {"scholastic achievements", "professional experience", "technical projects", "other projects",
            "technical skills", "positions of responsibility", "electrical engineering", "extra curriculars"}


def resume_text() -> str:
    from pypdf import PdfReader
    return "\n".join((p.extract_text() or "") for p in PdfReader(str(config.RESUME)).pages)


def resume_links() -> list[str]:
    from pypdf import PdfReader
    out = []
    for page in PdfReader(str(config.RESUME)).pages:
        for a in page.get("/Annots") or []:
            uri = (a.get_object().get("/A") or {}).get("/URI")
            if uri and uri not in out:
                out.append(str(uri))
    return out


def _heuristic(text: str, links: list[str]) -> dict:
    p: dict = {}
    m = next((l[7:] for l in links if l.startswith("mailto:")), None) or (re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text) or [None])[0]
    p["email"] = m or ""
    wa = next((l for l in links if "wa.me/" in l), None)
    if wa:
        digits = re.sub(r"\D", "", wa.split("wa.me/")[1])
        p["phone"] = "+" + digits
    else:
        m = re.search(r"\+\d[\d\s-]{8,16}\d", text)
        p["phone"] = re.sub(r"[\s-]", "", m.group(0)) if m else ""
    p["linkedin"] = next((l for l in links if "linkedin.com" in l), "")
    p["github"] = next((l for l in links if "github.com" in l), "")
    p["website"] = next((l for l in links if not re.search(r"linkedin|github|wa\.me|mailto:", l)), "")
    # name: a 2-3 word capitalised line whose words also appear in the email / LinkedIn slug
    hay = (p["email"] + " " + p["linkedin"]).lower()
    for line in text.splitlines():
        line = line.strip()
        if re.fullmatch(r"[A-Z][a-z]+(?: [A-Z][a-z]+){1,2}", line) and line.lower() not in HEADINGS:
            if sum(w.lower() in hay for w in line.split()) >= 2:
                parts = line.split()
                p["first_name"], p["last_name"] = parts[0], parts[-1]
                break
    m = re.search(r"(Indian Institute of Technology [A-Z][a-z]+|[A-Z][\w ]+ University|University of [A-Z][\w ]+|[A-Z][\w ]+ Institute of Technology)", text)
    p["university"] = m.group(1).strip() if m else ""
    m = re.search(r"Dual Degree \([^)]+\)|B\.?Tech[^\n,]*|Bachelor[^\n,]*|M\.?Tech[^\n,]*|Master[^\n,]*", text)
    p["degree"] = m.group(0).strip() if m else ""
    m = re.search(r"(Electrical|Computer|Mechanical|Civil|Chemical|Aerospace|Electronics?)( and [A-Z]\w+)? Engineering|Computer Science|Mathematics|Physics|Data Science", text)
    p["major"] = m.group(0) if m else ""
    m = re.search(r"Graduation\s.*?\b(20\d\d)\b\s+(\d+(?:\.\d+)?)", text)
    if m:
        p["grad_year"], p["gpa"] = m.group(1), m.group(2)
        p["gpa_scale"] = "10" if float(m.group(2)) > 4.3 else "4"
    return p


def _from_llm(text: str, links: list[str]) -> dict:
    keys = ", ".join(k for k, _ in FIELDS)
    return llm.ask_json(
        "You extract structured candidate data from a resume. Reply with one JSON object only. Use empty strings for unknown values. Never guess.",
        f"Keys: {keys}.\nPhone must include the country code. Links found in the PDF: {links}\n\nRESUME:\n{text[:12000]}",
    )


def build() -> dict:
    text, links = resume_text(), resume_links()
    p = _heuristic(text, links)
    if llm.available():
        try:
            for k, v in _from_llm(text, links).items():
                if v and (not p.get(k) or k in ("university", "degree", "major", "city", "country", "state", "grad_month")):
                    p[k] = str(v)
        except Exception as e:  # LLM is optional here
            print(f"(LLM extraction skipped: {e})")
    return {k: p.get(k, "") for k, _ in FIELDS}


def load() -> dict:
    if not config.PROFILE.exists():
        return {}
    p = json.loads(config.PROFILE.read_text(encoding="utf-8"))
    return p


def save(p: dict):
    config.PROFILE.parent.mkdir(parents=True, exist_ok=True)
    config.PROFILE.write_text(json.dumps(p, indent=2, ensure_ascii=False), encoding="utf-8")


def derived(p: dict) -> dict:
    """Extra values forms ask for, computed from the profile."""
    d = dict(p)
    d["full_name"] = f"{p.get('first_name', '')} {p.get('last_name', '')}".strip()
    d["location"] = ", ".join(x for x in (p.get("city"), p.get("state"), p.get("country")) if x)
    d["city_country"] = ", ".join(x for x in (p.get("city"), p.get("country")) if x)
    phone = p.get("phone", "")
    m = re.match(r"\+(\d{1,3})(\d{6,})$", re.sub(r"[\s-]", "", phone))
    if phone.startswith("+91") and len(re.sub(r"\D", "", phone)) == 12:
        d["phone_cc"], d["phone_national"] = "+91", re.sub(r"\D", "", phone)[2:]
    elif m:
        d["phone_cc"], d["phone_national"] = "+" + m.group(1), m.group(2)
    d["graduation"] = f"{p.get('grad_month', '')} {p.get('grad_year', '')}".strip()
    d["current_company"] = p.get("university", "")
    d["current_title"] = "Student"
    return d
