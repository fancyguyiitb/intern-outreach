"""People (name + title) from a page without an LLM: schema.org JSON-LD / microdata Person, then a
"name line followed by a title line" heuristic over the visible text. The LLM is only asked when
these find fewer than two people on a page that looks like a team page."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from selectolax.lexbor import LexborHTMLParser

from .text import visible_text

TITLE_WORDS = re.compile(
    r"\b(founder|co-?founder|ceo|cto|coo|cfo|cpo|chief|president|vice president|vp|head|director|manager|lead|"
    r"engineer|engineering|architect|officer|partner|principal|recruit\w*|talent|hr|human resources|people|"
    r"product|developer|scientist|designer|consultant|advisor|md|managing)\b",
    re.I,
)
NOT_NAME = {
    "our", "team", "the", "meet", "about", "us", "contact", "leadership", "management", "board", "advisors", "careers",
    "join", "home", "company", "privacy", "policy", "terms", "read", "more", "view", "profile", "learn", "blog", "news",
    "founders", "founder", "investors", "partners", "products", "solutions", "services", "india", "private", "limited",
    "pvt", "ltd", "technologies", "copyright", "all", "rights", "reserved", "email", "phone", "address", "office", "follow",
    "linkedin", "twitter", "instagram", "facebook", "youtube", "we", "are", "hiring", "apply", "now", "get", "in", "touch",
    "head", "chief", "officer", "director", "manager", "engineer", "lead", "vp", "ceo", "cto", "and", "of", "for", "with",
}
_NAME_TOKEN = re.compile(r"^[A-Z][a-zA-Z'\-]{1,20}\.?$|^[A-Z]\.$")


@dataclass(frozen=True)
class RulePerson:
    full_name: str
    title: str
    evidence: str


def looks_like_name(line: str) -> bool:
    line = line.strip()
    if not (4 <= len(line) <= 40) or any(ch.isdigit() for ch in line) or "@" in line or "|" in line:
        return False
    toks = line.replace(",", " ").split()
    if not (2 <= len(toks) <= 4):
        return False
    if any(t.lower().strip(".") in NOT_NAME for t in toks):
        return False
    if not all(_NAME_TOKEN.match(t) for t in toks):
        return False
    real = sum(1 for t in toks if len(t.strip(".")) > 1)
    initials = len(toks) - real
    return real >= 2 or (real >= 1 and initials >= 1)


def looks_like_title(line: str) -> bool:
    line = line.strip()
    return 2 <= len(line) <= 90 and bool(TITLE_WORDS.search(line)) and "@" not in line


def _from_jsonld(tree) -> list[RulePerson]:
    out: list[RulePerson] = []

    def walk(node):
        if isinstance(node, list):
            for n in node:
                walk(n)
        elif isinstance(node, dict):
            t = node.get("@type")
            types = t if isinstance(t, list) else [t]
            if "Person" in types and isinstance(node.get("name"), str):
                title = node.get("jobTitle") or ""
                if isinstance(title, list):
                    title = ", ".join(str(x) for x in title)
                out.append(RulePerson(node["name"].strip(), str(title).strip(), "schema.org Person"))
            for k in ("founder", "founders", "employee", "employees", "member", "members", "author", "@graph"):
                if k in node:
                    walk(node[k])
    for s in tree.css('script[type="application/ld+json"]'):
        try:
            walk(json.loads(s.text() or ""))
        except (ValueError, TypeError):
            continue
    return out


def _from_microdata(tree) -> list[RulePerson]:
    out = []
    for el in tree.css('[itemtype*="schema.org/Person"]'):
        n = el.css_first('[itemprop="name"]')
        t = el.css_first('[itemprop="jobTitle"]')
        if n:
            out.append(RulePerson(n.text(strip=True), t.text(strip=True) if t else "", "microdata Person"))
    return out


def _from_lines(text: str) -> list[RulePerson]:
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    out = []
    for i, line in enumerate(lines):
        if looks_like_name(line):
            for j in (i + 1, i + 2):
                if j < len(lines) and looks_like_title(lines[j]) and not looks_like_name(lines[j]):
                    out.append(RulePerson(line, lines[j][:90], f"{line} / {lines[j][:60]}"))
                    break
            continue
        # "Priya Sharma, CTO" on one line
        m = re.match(r"^(.{4,40}?)\s*[,–—|:]\s*(.{2,80})$", line) or re.match(r"^(.{4,40}?)\s+-\s+(.{2,80})$", line)
        if m and looks_like_name(m.group(1)) and looks_like_title(m.group(2)):
            out.append(RulePerson(m.group(1).strip(), m.group(2).strip(), line[:90]))
    return out


def extract_people(html: str) -> list[RulePerson]:
    try:
        tree = LexborHTMLParser(html)
    except Exception:
        return []
    found = _from_jsonld(tree) + _from_microdata(tree)
    found += _from_lines(visible_text(html))
    out: list[RulePerson] = []
    seen: set[str] = set()
    for p in found:
        name = re.sub(r"\s+", " ", p.full_name).strip()
        key = name.lower()
        if not name or key in seen or len(name.split()) < 2:
            continue
        seen.add(key)
        out.append(RulePerson(name, p.title, p.evidence))
    return out
