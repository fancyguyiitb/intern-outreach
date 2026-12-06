"""Decides what goes into every form field.

Order: profile rules -> answers learned before (canonical + exact/fuzzy) -> LLM (batched, one call
per application) -> ask the user in the terminal. Anything the user types is remembered, so the
same question never has to be answered twice.
"""
from __future__ import annotations

import difflib
import json
import re

from . import llm
from .store import Store, normalize

# --------------------------------------------------------------------------- profile rules
# (pattern on the normalized label, profile key). Only applied to short labels so that
# "Which discipline are you interested in at X?" does not get the candidate's major.
PROFILE_RULES = [
    (r"^(legal )?first name|^given name|^preferred (first )?name", "first_name"),
    (r"^(legal )?last name|^surname|^family name", "last_name"),
    (r"^(full |legal |your )?name$|^full (legal )?name|^name first and last", "full_name"),
    (r"^(confirm )?e ?mail( address)?$|^your email|^email", "email"),
    (r"phone|mobile|telephone|whatsapp", "phone"),
    (r"linkedin", "linkedin"),
    (r"github", "github"),
    (r"portfolio|personal (website|site)|^website|^other website|^blog|^personal url", "website"),
    (r"^(current )?location$|^where are you (located|based)|^(current )?city|^location city|^city and country|^address$|^current address|^home address", "location"),
    (r"^country$|^country of residence|^current country", "country"),
    (r"^school( name)?$|^university|^college|^institution|^school or university|^educational institution", "university"),
    (r"^degree( type)?$|^highest degree|^degree program|^current degree", "degree"),
    (r"^discipline$|^major$|^field of study|^area of study|^course of study|^major field", "major"),
    (r"graduation (date|year)|expected graduation|^grad(uation)? year|^class of|^when (do|will) you graduate", "graduation"),
    (r"\bgpa\b|grade point|\bcpi\b|\bcgpa\b", "gpa"),
    (r"^current (company|employer)|^company$|^current organi[sz]ation|^organi[sz]ation$", "current_company"),
    (r"^current (job )?(title|role|position)|^job title", "current_title"),
]

# --------------------------------------------------------------------------- canonical questions
# Asked once (at setup or the first time they appear), then reused for every form that asks
# the same thing in different words. These are facts only the candidate can give.
CANON = [
    ("work_auth_us", r"authori[sz]ed to work.*(united states|\bu ?s\b|usa|america)|(united states|\bu ?s\b).*work authori[sz]ation|eligible to work in the (united states|us)",
     "Are you legally authorized to work in the United States?", ["Yes", "No"]),
    ("sponsor_uk", r"(sponsor|visa).*(\buk\b|united kingdom|britain)|(\buk\b|united kingdom|britain).*(sponsor|visa)",
     "Would you need visa sponsorship to work in the UK?", ["Yes", "No"]),
    ("sponsor_eu", r"(sponsor|visa).*(\beu\b|europe|eea|germany|france|netherlands|switzerland|spain|ireland|sweden)|(\beu\b|europe|eea|germany|france|netherlands).*(sponsor|visa)",
     "Would you need visa sponsorship to work in the EU?", ["Yes", "No"]),
    ("sponsor_us", r"(require|need).*(sponsor|visa).*(united states|\bu ?s\b|usa)|(sponsor|visa).*(united states|\bu ?s\b)|(now or in the future).*(sponsor|visa)|(require|need).*(sponsorship|visa)",
     "Will you now or in the future require visa sponsorship (e.g. H-1B) to work in the US?", ["Yes", "No"]),
    ("work_auth_eu", r"(authori[sz]ed|eligible|right) to work.*(\beu\b|european|europe|eea|germany|france|netherlands|switzerland|spain|ireland|sweden)",
     "Are you authorized to work in the EU (without sponsorship)?", ["Yes", "No"]),
    ("work_auth_uk", r"(authori[sz]ed|eligible|right) to work.*(\buk\b|united kingdom|britain)",
     "Do you have the right to work in the UK?", ["Yes", "No"]),
    ("work_auth_any", r"(legally )?(authori[sz]ed|eligible|right) to work|work (authori[sz]ation|permit)",
     "Generic: are you authorized to work in the country of the job (no sponsorship needed)?", ["Yes", "No"]),
    ("relocate", r"relocat", "Are you willing to relocate for an internship?", ["Yes", "No"]),
    ("in_office", r"(in[- ]office|on[- ]?site|in person|in-person|hybrid).*(able|willing|comfortable|work)|(able|willing).*(work|commute).*(office|on[- ]?site|in person)",
     "Are you able to work in-office / on-site if the role requires it?", ["Yes", "No"]),
    ("start_date", r"earliest (start|available)|start date|when (can|could|would) you start|availability to start|available to start|notice period",
     "Earliest internship start date / availability (e.g. 'May 2027, available for 10-12 weeks')", None),
    ("duration", r"how long.*(available|intern)|(internship )?duration|how many (weeks|months)",
     "How long are you available for an internship (e.g. '10-12 weeks')?", None),
    ("salary", r"salary|compensation|pay expectation|desired (base|pay|rate)|expected (pay|salary|rate|stipend)|hourly rate|stipend",
     "Expected compensation (e.g. 'Open to the standard intern rate')", None),
    ("hear_about", r"how did you (hear|find|learn|come across)|where did you (hear|find|see)|referral source|^source$",
     "How did you hear about roles (default answer for 'how did you hear about us')?", None),
    ("referred", r"were you referred|referred by|employee referral|referral name|who referred",
     "Were you referred by an employee? (answer 'No' unless you have a referral)", ["No", "Yes"]),
    ("worked_before", r"(previously|ever|have you) (worked|been employed|interned).*(here|for us|at|company)|former employee",
     "Have you previously worked for any company you're applying to? (usually No)", ["No", "Yes"]),
    ("age_18", r"(18|eighteen) (years|or older)|at least 18|over 18|of legal age",
     "Are you at least 18 years old?", ["Yes", "No"]),
    ("export_control", r"export control|\bitar\b|\bear\b|u ?s person|us citizen or permanent resident|citizenship status",
     "US export control: are you a US citizen, permanent resident, or protected individual?", ["No", "Yes"]),
    ("gender", r"\bgender\b|\bsex\b", "Voluntary EEO: gender (or 'Decline to self-identify')", None),
    ("race", r"\brace\b|ethnicit", "Voluntary EEO: race/ethnicity (or 'Decline to self-identify')", None),
    ("hispanic", r"hispanic|latin[oax]", "Voluntary EEO: are you Hispanic/Latino? (or 'Decline to self-identify')", None),
    ("veteran", r"veteran", "Voluntary EEO: veteran status (e.g. 'I am not a protected veteran')", None),
    ("disability", r"disabilit", "Voluntary EEO: disability status (or 'I do not wish to answer')", None),
    ("pronouns", r"pronoun", "Preferred pronouns (blank to skip)", None),
    ("lgbtq", r"sexual orientation|lgbt|transgender", "Voluntary: sexual orientation / LGBTQ+ question (or 'Prefer not to say')", None),
]
CONSENT_RE = re.compile(r"\b(i agree|agree to|consent|acknowledge|i have read|privacy (policy|notice)|terms|certify|confirm that|i understand|data processing|gdpr|accept)\b", re.I)
DECLINE_WORDS = ("decline", "prefer not", "don't wish", "do not wish", "not to answer", "rather not", "choose not", "not specified")
YES = {"yes", "y", "true", "i am", "i do", "i have", "i will"}
NO = {"no", "n", "false", "i am not", "i do not", "i don't", "i will not", "none"}


def canon_for(label: str) -> tuple | None:
    n = normalize(label)
    for c in CANON:
        if re.search(c[1], n):
            return c
    return None


def profile_value(label: str, prof: dict) -> str | None:
    n = normalize(label)
    if len(n) > 60:
        return None
    for pat, key in PROFILE_RULES:
        if re.search(pat, n):
            v = prof.get(key)
            return v if v else None
    return None


def choose_option(answer, options: list[str]) -> str | None:
    """Map a free-text answer onto one of the visible options."""
    if answer is None or not options:
        return None
    a = str(answer).strip()
    al = a.lower()
    if not al:
        return None
    for o in options:
        if o.strip().lower() == al:
            return o
    if any(w in al for w in DECLINE_WORDS):
        for o in options:
            if any(w in o.lower() for w in DECLINE_WORDS):
                return o
    first = re.split(r"[\s,.;:]+", al)[0]
    if first in YES or al in YES:
        for o in options:
            if re.match(r"^\s*yes\b", o, re.I):
                return o
    if first in NO or al in NO:
        for o in options:
            if re.match(r"^\s*no\b", o, re.I):
                return o
    # most specific first: "India" must pick "India +91", not "British Indian Ocean Territory"
    for o in options:
        if re.match(re.escape(al) + r"\b", o.strip().lower()):
            return o
    for o in options:
        ol = o.strip().lower()
        if len(ol) >= 3 and re.match(re.escape(ol) + r"\b", al):
            return o
    if len(al) > 3:
        for o in options:
            if re.search(r"\b" + re.escape(al) + r"\b", o.lower()):
                return o
    best = difflib.get_close_matches(al, [o.lower() for o in options], n=1, cutoff=0.75)
    if best:
        return next(o for o in options if o.lower() == best[0])
    return None


def ask_user(question: str, options: list[str] | None, required: bool, context: str = "", hint: str = "") -> str | None:
    print()
    print(f"  ? {question}" + ("  (required)" if required else "  (optional, Enter to skip)"))
    if context:
        print(f"    for: {context}")
    if hint:
        print(f"    hint: {hint}")
    if options:
        for i, o in enumerate(options, 1):
            print(f"      {i}) {o}")
    while True:
        try:
            raw = input("    > ").strip()
        except EOFError:
            return None
        if not raw:
            if required:
                print("    (required: type an answer, or 'skip' to skip this application)")
                continue
            return None
        if raw.lower() == "skip":
            raise SkipApplication("user skipped")
        if options and raw.isdigit() and 1 <= int(raw) <= len(options):
            return options[int(raw) - 1]
        return raw


class SkipApplication(Exception):
    pass


class Brain:
    def __init__(self, store: Store, prof: dict, resume_text: str, interactive: bool = True):
        self.store = store
        self.prof = prof
        self.resume = resume_text
        self.interactive = interactive

    # ------------------------------------------------------------------ setup
    def setup_questions(self, only_missing: bool = True):
        print("\nA few facts only you can give. They are asked once and reused on every form.")
        for key, _pat, question, options in CANON:
            if only_missing and self.store.recall("", key=f"canon:{key}"):
                continue
            a = ask_user(question, options, required=False)
            if a is not None:
                self.store.remember(question, a, "setup", key=f"canon:{key}")

    # ------------------------------------------------------------------ resolve
    def plan(self, fields: list[dict], job: dict) -> list[dict]:
        """Return [{field, answer, source}] for every field we intend to touch."""
        plan, pending = [], []
        for f in fields:
            kind, label = f["kind"], f["label"]
            if kind == "file":
                plan.append({"field": f, "answer": self._file_choice(f), "source": "rule"})
                continue
            if f.get("value") and kind not in ("checkbox",):
                continue  # already filled (prefill / autofill)
            if kind == "checkbox" and CONSENT_RE.search(label) and not canon_for(label):
                plan.append({"field": f, "answer": "checked", "source": "rule"})
                continue
            ans, src = self._known(f)
            if ans is not None:
                plan.append({"field": f, "answer": ans, "source": src})
            else:
                pending.append(f)
        if pending and llm.available():
            for f, ans, status, reusable in self._llm(pending, job):
                if status == "ok" and ans not in (None, "", []):
                    plan.append({"field": f, "answer": ans, "source": "llm"})
                    if reusable and f["kind"] not in ("textarea",) and isinstance(ans, str) and len(ans) < 120:
                        self.store.remember(f["label"], ans, "llm")
                elif status == "needs_user" or f["required"]:
                    plan.append({"field": f, "answer": None, "source": "ask"})
        else:
            plan.extend({"field": f, "answer": None, "source": "ask"} for f in pending if f["required"])
        # ask the user for whatever is still missing and required, and learn it
        for item in plan:
            if item["answer"] is None and item["source"] == "ask":
                f = item["field"]
                if not self.interactive:
                    item["source"] = "missing"
                    continue
                c = canon_for(f["label"])
                ans = ask_user(f["label"], f["options"] or None, f["required"], context=f"{job.get('company')} - {job.get('role')}",
                               hint=c[2] if c else "")
                if ans is not None:
                    item.update(answer=ans, source="user")
                    self.store.remember(f["label"], ans, "user")
                    if c:
                        self.store.remember(c[2], ans, "user", key=f"canon:{c[0]}")
        return [p for p in plan if p["answer"] not in (None, "")]

    def _file_choice(self, f: dict) -> str | None:
        l = f["label"].lower()
        if "autofill" in l:
            return None
        if re.search(r"cover", l):
            return "cover_letter" if f["required"] else None
        if re.search(r"resume|\bcv\b|curriculum", l) or f["required"]:
            return "resume"
        return None

    def _known(self, f: dict) -> tuple[object, str]:
        label, opts, kind = f["label"], f["options"], f["kind"]
        pv = profile_value(label, self.prof)
        if pv:
            if opts:
                o = choose_option(pv, opts)
                if o:
                    return o, "profile"
            else:
                return pv, "profile"
        c = canon_for(label)
        if c:
            row = self.store.recall("", key=f"canon:{c[0]}")
            if row:
                a = row["answer"]
                if kind == "checkbox":
                    return ("checked" if a.lower().startswith("y") else "unchecked"), "memory"
                if opts:
                    o = choose_option(a, opts)
                    if o:
                        return o, "memory"
                elif kind != "textarea" or len(a) > 2:
                    return a, "memory"
        row = self.store.recall(label)
        if row:
            a = row["answer"]
            if kind == "checkbox_group":
                try:
                    vals = json.loads(a) if a.startswith("[") else [a]
                except json.JSONDecodeError:
                    vals = [a]
                picked = [choose_option(v, opts) for v in vals]
                if all(picked):
                    return picked, "memory"
            elif opts:
                o = choose_option(a, opts)
                if o:
                    return o, "memory"
            else:
                return a, "memory"
        return None, ""

    def _llm(self, fields: list[dict], job: dict):
        known = [{"q": r["question"], "a": r["answer"]} for r in self.store.all_answers()]
        spec = [{"id": f["id"], "question": f["label"], "type": f["kind"], "required": f["required"],
                 **({"options": f["options"]} if f["options"] else {})} for f in fields]
        system = (
            "You fill internship application forms for the candidate described below. "
            'Reply with JSON: {"answers": {"<id>": {"answer": <string or list>, "status": "ok" | "needs_user", "reusable": true | false}}}.\n'
            "Rules:\n"
            "- Use only facts in PROFILE, RESUME and KNOWN ANSWERS. Never invent experience, numbers, dates, legal or visa status, demographics, salary, availability or contact details.\n"
            "- If a question needs a personal fact you do not have, return status needs_user (unless KNOWN ANSWERS cover it, possibly worded differently).\n"
            "- If options are given, the answer must be exactly one option string (for checkbox_group, a list of option strings).\n"
            "- Voluntary demographic questions: pick the decline / prefer-not-to-say option when one exists, unless KNOWN ANSWERS say otherwise.\n"
            "- A checkbox answer is \"checked\" or \"unchecked\".\n"
            "- Long-form questions (motivation, why this company, a project, cover letter, statement of purpose): write in first person as the candidate, specific to this company and role using JOB DESCRIPTION, grounded in real RESUME items. 80-180 words unless the question sets a length. Plain text, no markdown, no em dashes, no buzzword filler; sound like a thoughtful engineering student.\n"
            "- reusable is true only for short factual answers that do not depend on this job.\n"
            "- Optional fields you cannot answer well: answer \"\" with status ok."
        )
        user = json.dumps({
            "PROFILE": self.prof, "KNOWN ANSWERS": known,
            "JOB": {"company": job.get("company"), "role": job.get("role"), "location": job.get("location"),
                    "description": (job.get("description") or "")[:6000]},
            "FIELDS": spec,
        }, ensure_ascii=False) + "\n\nRESUME:\n" + self.resume[:9000]
        try:
            out = llm.ask_json(system, user).get("answers", {})
        except Exception as e:
            print(f"  (LLM unavailable for this form: {e})")
            out = {}
        for f in fields:
            a = out.get(str(f["id"])) or {}
            ans = a.get("answer")
            if f["options"] and isinstance(ans, str):
                ans = choose_option(ans, f["options"]) or None
            if f["kind"] == "checkbox_group" and isinstance(ans, list):
                ans = [choose_option(x, f["options"]) for x in ans]
                ans = [x for x in ans if x] or None
            yield f, ans, a.get("status", "needs_user" if f["required"] else "ok"), bool(a.get("reusable"))

    # ------------------------------------------------------------------ cover letters
    def cover_letter(self, job: dict) -> str:
        if not llm.available():
            return ""
        out = llm.ask_json(
            "Write a concise internship cover letter (180-250 words) in first person for the candidate. Ground every claim in the resume. "
            'Plain text, no em dashes, no placeholders. Reply as JSON {"letter": "..."}.',
            json.dumps({"PROFILE": self.prof, "JOB": {k: job.get(k) for k in ("company", "role", "location")},
                        "DESCRIPTION": (job.get("description") or "")[:5000]}) + "\n\nRESUME:\n" + self.resume[:8000],
        )
        return out.get("letter", "")
