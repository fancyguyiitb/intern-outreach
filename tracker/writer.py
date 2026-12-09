"""AI-written variations of the cold email: same facts, a different style and subject per contact.

The base is your template (emailer/templates/*.md) plus the text of resume.pdf. The model rewrites the
greeting-to-closing part only; your signature block (name, phone, emails, GitHub, LinkedIn) is always
appended unchanged, and the resume link is checked to be present. Styles live in emailer/styles.json.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache

from applier import llm

import email_sender as es

from . import config

STYLES_PATH = config.ROOT / "emailer" / "styles.json"
CONTROL = "original"


def styles(enabled_only: bool = True) -> list[dict]:
    data = json.loads(STYLES_PATH.read_text(encoding="utf-8"))
    out = data.get("styles", [])
    return [s for s in out if s.get("enabled", True)] if enabled_only else out


def style(key: str) -> dict:
    for s in styles(enabled_only=False):
        if s["key"] == key:
            return s
    raise ValueError(f"unknown style {key}")


@lru_cache(maxsize=1)
def resume_text() -> str:
    try:
        from applier.profile import resume_text as rt

        return rt()[:7000]
    except Exception:  # noqa: BLE001
        return ""


def _split_signature(template: str) -> tuple[str, str]:
    """-> (body up to the closing line, signature block after it: name, phone, emails, links)."""
    lines = template.rstrip().splitlines()
    for i, line in enumerate(lines):
        if re.match(r"\s*(sincerely|best|regards|thanks|thank you|warm regards|best regards)[,!.]?\s*$", line, re.I):
            return "\n".join(lines[:i]).rstrip(), "\n".join(lines[i + 1 :]).strip()
    return template, ""


def resume_url() -> str:
    m = re.search(r"\]\((https?://drive\.google\.com[^)\s]+)\)", es.MAIN_EMAIL_TEMPLATE)
    return m.group(1) if m else es.RESUME_LINK


SYSTEM = """You write one cold email from a student asking for an internship, in a given style.
Return JSON: {"subject": "...", "body": "..."}.
Rules:
- Facts ONLY from the BASE EMAIL and the RESUME. Never invent projects, numbers, employers, skills or
  anything about the company beyond its name.
- Keep the ask exactly: a remote internship in software roles, long-term (6+ months), starting January,
  because the student genuinely wants to learn and build. Never mention summer or in-office.
- Body format: plain text with light markdown only: paragraphs separated by a blank line, bullets as
  "* " lines, **bold** sparingly, links as [text](url). No headings, no emojis, no placeholders.
- Start with a greeting to the recipient's first name (or "Hi team" if the name is "There"/"Team").
- Include the resume link exactly once as [resume](RESUME_URL) (the PDF is also attached on first emails).
- End with a closing word line (e.g. "Best regards,") and NOTHING after it: the signature with name,
  phone, emails, GitHub and LinkedIn is appended automatically. Do not write the name or contact details.
- Make the wording your own: do not copy sentences from the base email verbatim; this email must read
  differently from the other emails sent in the same style.
- Subject: under 9 words, specific, no clickbait, no ALL CAPS, no "Summer"/"in-office"."""


def compose(kind: str, style_key: str, name: str, company: str) -> tuple[str, str]:
    """-> (subject, markdown body ready for es.render_email_html, braces escaped)."""
    template = es.MAIN_EMAIL_TEMPLATE if kind == "send" else es.FOLLOWUP_EMAIL_TEMPLATE
    default_subject = es.DEFAULT_SUBJECT if kind == "send" else es.FOLLOWUP_SUBJECT
    first, comp = es.format_name(name), es.format_company(company)
    if style_key == CONTROL:
        return default_subject, template
    st = style(style_key)
    _, signature = _split_signature(es.MAIN_EMAIL_TEMPLATE)
    base = template.format(name=first, company=comp, resume_link=resume_url())
    url = resume_url()
    what = (
        "FIRST cold email (resume PDF attached)."
        if kind == "send"
        else "FOLLOW-UP to a first email sent about a week ago with no reply: short (under 80 words), polite, "
        "refers back to the earlier email, restates the ask in one line, no bullets. Nothing is attached to "
        "this email: link the resume, never say it is attached."
    )
    user = (
        f"STYLE: {st['name']}\n{st['instructions']}\n\nTHIS EMAIL: {what}\n"
        f"RECIPIENT first name: {first}\nCOMPANY (use its natural short name, e.g. 'Veritas' for "
        f"'VERITAS TECHNOLOGIES LLC'): {company or comp}\nRESUME_URL: {url}\n\n"
        f"BASE EMAIL (the student's own template):\n{base}\n\nRESUME:\n{resume_text()}"
    )
    with llm.span("write_email", tags=["email", style_key, kind], style=style_key, kind=kind, app="tracker"):
        out = llm.ask_json(SYSTEM, user)
    subject = re.sub(r"\s+", " ", str(out.get("subject") or "")).strip().strip('"') or default_subject
    body = str(out.get("body") or "").strip()
    if len(body) < 60:
        raise RuntimeError("model returned an empty email")
    if url and url not in body:
        body += f"\n\nMy [resume]({url}) is here for quick reference."
    # drop anything the model wrote after its closing line, then append the real signature
    lines = body.splitlines()
    # the closing is the last short line ending in a comma ("Best regards,", "Cheers,"); cut after it
    idx = max((i for i, ln in enumerate(lines) if ln.strip().endswith(",") and len(ln.strip()) <= 30), default=None)
    if idx is not None and idx >= len(lines) - 4:
        head, closing = "\n".join(lines[:idx]).rstrip(), lines[idx].strip()
    else:
        head, closing = body, "Best regards,"
    body = f"{head}\n\n{closing}\n{signature}" if signature else body
    body = body.replace("{", "{{").replace("}", "}}")  # es.render_email_html calls str.format
    return subject[:120], body
