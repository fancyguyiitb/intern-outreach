"""Reply analysis with OpenAI: category, sentiment, dead-end call, next step and a draft reply."""
from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from applier import llm  # same OpenAI client and model settings as the applier

import email_sender as es

from . import config, db, delivery, events, sheets

CATEGORIES = [
    "interested",      # wants to talk / move forward
    "interview",       # schedules or asks for a call/interview/assignment
    "referral",        # points to another person, team or form
    "info_request",    # asks a question (availability, CV, dates, location)
    "not_hiring",      # no openings now, maybe later
    "rejection",       # clear no
    "unsubscribe",     # asks not to be contacted
    "auto_reply",      # out of office / ticket bot / generic autoresponder
    "bounce",          # a delivery failure notice sent by the company's own mail server
    "other",
]
GONE = re.compile(
    r"no longer (with|at|active|associated|employed|working|part of|connected)|(has|have) left (the )?(company|organi[sz]ation|\w+)|"
    r"account (is )?(no longer|in)active|mailbox (is )?(no longer|in)active|not (with|at) .{0,30} anymore",
    re.I,
)
CATEGORY_STATUS = {
    "interested": "interested",
    "interview": "interviewing",
    "referral": "replied",
    "info_request": "replied",
    "not_hiring": "dead_end",
    "rejection": "dead_end",
    "unsubscribe": "dead_end",
    "auto_reply": None,   # keeps the current status: a person has not answered yet
    "bounce": "bounced",
    "other": "replied",
}

SYSTEM = f"""You help a student manage replies to cold emails asking for a software internship.
Read the conversation and judge the LATEST message from the recipient's side.
Return JSON with exactly these keys:
- "category": one of {CATEGORIES}
- "sentiment": "positive" | "neutral" | "negative"
- "score": number from -1 (hostile/final no) to 1 (enthusiastic yes)
- "summary": one short sentence: what they said
- "dead_end": true if this contact should not be pursued any further: clear rejection, no openings
  with no door left open, asked not to be contacted, the person has left the company, or the mailbox
  is inactive (also when that comes as an auto reply). Polite "not now, try in a few months" is dead_end
  true unless they explicitly invite a later follow-up. A plain out-of-office is NOT a dead end.
- "new_contacts": list of {{"email": ..., "name": ...}} for every other address they point the student to
  (HR, a colleague, a careers mailbox), [] if none. Never include the contact's own address.
- "next_action": short imperative for the student (e.g. "Send availability for a call next week")
- "reply_needed": true if a human reply from the student is appropriate (false for auto replies,
  unsubscribe requests and flat rejections, where silence or a one-line thanks is best)
- "draft_reply": if reply_needed, the body of the student's reply to the person who wrote the latest
  message, sent in the same thread: plain text, no "Subject:" line, starts with a greeting to that
  person. Warm, concise (under 150 words), thanks them, answers their questions using only facts from
  the student profile, proposes a concrete next step, signs off with the student's name. If they
  pointed to someone else (HR, a colleague), thank them and ask them to pass it on or confirm the
  student may write to that address. Otherwise "".
The STUDENT PROFILE is what the student wants NOW (e.g. remote, 6+ months, starting January). Older
emails in the thread may describe an earlier ask (e.g. a summer in-office internship): when they
differ, follow the profile.
Never invent facts about the student that are not in the profile. Write in the language of their message."""


def _ask(user: str, tries: int = 3) -> dict:
    """llm.ask_json with retries: dropped connections happen on long runs."""
    for attempt in range(tries):
        try:
            return llm.ask_json(SYSTEM, user)
        except RuntimeError as exc:
            if attempt == tries - 1 or "OPENAI_API_KEY" in str(exc):
                raise
            time.sleep(3 * (attempt + 1))
    raise RuntimeError("unreachable")


def _profile() -> str:
    """What the student told every contact: the main template, filled for a neutral company."""
    try:
        return es.MAIN_EMAIL_TEMPLATE.format(name="<name>", company="<company>", resume_link=es.RESUME_LINK)
    except (KeyError, IndexError, ValueError):
        return es.MAIN_EMAIL_TEMPLATE


def _conversation(con, email: str) -> tuple[str, list[str]]:
    msgs = con.execute(
        "SELECT msgid, direction, date, from_addr, subject, body FROM messages WHERE contact_email=? ORDER BY date",
        (email,),
    ).fetchall()
    lines, new_ids = [], []
    for m in msgs:
        who = "STUDENT" if m["direction"] == "out" else f"THEM ({m['from_addr']})"
        body = m["body"] or ("[the student's cold email or follow-up, as in the profile]" if m["direction"] == "out" else "")
        lines.append(f"--- {who} on {(m['date'] or '')[:10]} | Subject: {m['subject']}\n{body.strip()}")
        if m["direction"] != "out":
            new_ids.append(m["msgid"])
    return "\n\n".join(lines), new_ids


def analyze(email: str, apply_status: bool = True) -> dict:
    """Analyze one contact's latest reply, store the result and a draft, maybe change status."""
    email = email.lower()
    with db.connect() as con:
        c = con.execute("SELECT * FROM contacts WHERE email=?", (email,)).fetchone()
        if c is None:
            raise KeyError(email)
        msgs = con.execute(
            "SELECT direction FROM messages WHERE contact_email=? AND direction!='out' ORDER BY date", (email,)
        ).fetchall()
        convo, ids = _conversation(con, email)
        last = con.execute(
            "SELECT body FROM messages WHERE contact_email=? AND direction='in' ORDER BY date DESC LIMIT 1", (email,)
        ).fetchone()
        last_in = (last["body"] if last else "") or ""

    if msgs and all(m["direction"] == "bounce" for m in msgs):  # analyze() called by hand on a bounced contact
        result = {
            "category": "bounce", "sentiment": "neutral", "score": 0, "summary": "The email bounced: address not deliverable.",
            "dead_end": True, "next_action": "Find another address for this company", "reply_needed": False, "draft_reply": "",
        }
        status = "bounced"
    else:
        user = (
            f"STUDENT PROFILE (the cold email they sent):\n{_profile()}\n\n"
            f"CONTACT: {c['name']} at {c['company']} <{email}>\n\nCONVERSATION (oldest first):\n{convo}"
        )
        with llm.span("analyze_reply", tags=["reply-analysis"], app="tracker"):
            result = _ask(user)
        cat = result.get("category") if result.get("category") in CATEGORIES else "other"
        result["category"] = cat
        status = CATEGORY_STATUS.get(cat)
        if GONE.search(f"{result.get('summary', '')}\n{last_in}"):
            result["dead_end"] = True  # person left / mailbox inactive, even when it came as an auto reply
        if result.get("dead_end") and cat != "bounce":
            status = "dead_end"
        result["new_contacts"] = [
            n for n in (result.get("new_contacts") or [])
            if isinstance(n, dict) and "@" in str(n.get("email", "")) and str(n["email"]).lower() != email
        ]

    with db.connect() as con:
        con.execute(
            """UPDATE contacts SET category=?, sentiment=?, score=?, summary=?, next_action=?, analyzed_at=?,
                 needs_action=?, new_contacts=? WHERE email=?""",
            (
                result.get("category"), result.get("sentiment"), float(result.get("score") or 0),
                result.get("summary"), result.get("next_action"), db.now(),
                1 if result.get("reply_needed") else 0, json.dumps(result.get("new_contacts") or []), email,
            ),
        )
        if result.get("draft_reply"):
            subject = con.execute(
                "SELECT subject FROM messages WHERE contact_email=? ORDER BY date DESC LIMIT 1", (email,)
            ).fetchone()
            subj = (subject["subject"] if subject else "") or es.DEFAULT_SUBJECT
            if not subj.lower().startswith("re:"):
                subj = "Re: " + subj
            m = re.match(r"\s*subject:\s*(.+?)\n+", result["draft_reply"], re.I)
            if m:  # the model put a subject line in the body: move it to the subject field
                subj = m.group(1).strip()
                result["draft_reply"] = result["draft_reply"][m.end():]
            con.execute(
                """INSERT INTO drafts(contact_email, subject, body, updated_at) VALUES(?,?,?,?)
                   ON CONFLICT(contact_email) DO UPDATE SET subject=excluded.subject, body=excluded.body, updated_at=excluded.updated_at""",
                (email, subj, result["draft_reply"], db.now()),
            )
        con.executemany("UPDATE messages SET analyzed=1 WHERE msgid=?", [(i,) for i in ids])
        manual = c["status_source"] == "manual"

    result["status_changed"] = None
    events.bump()
    if apply_status and status and status in config.AUTO_STATUSES and not manual and status != c["status"]:
        sheets.set_status([email], status, source="auto")
        result["status_changed"] = status
    return result


def reset(emails: list[str] | None = None) -> None:
    """Mark replies as not analyzed, so the next analyze_pending() reads them again."""
    with db.connect() as con:
        if emails is None:
            con.execute("UPDATE messages SET analyzed=0 WHERE direction='in'")
        else:
            con.executemany("UPDATE messages SET analyzed=0 WHERE direction='in' AND contact_email=?", [(e,) for e in emails])


def pending() -> list[str]:
    """Contacts with a reply or bounce that has not been analyzed yet."""
    with db.connect() as con:
        return [
            r["contact_email"]
            for r in con.execute(
                "SELECT DISTINCT contact_email FROM messages WHERE analyzed=0 AND direction='in'"
            )
        ]


def analyze_pending(log: Callable[[str], None] = print, should_stop: Callable[[], bool] = lambda: False) -> dict:
    emails = pending()
    if not emails:
        log("No new replies to analyze.")
        return {"analyzed": 0}
    if not llm.available():
        log("OPENAI_API_KEY is not set: replies are marked 'replied' but not analyzed.")
    log(f"Analyzing {len(emails)} contacts with new replies ...")
    done, failed, changes = 0, 0, {}

    def one(e: str):
        if should_stop():
            return e, None, "stopped"
        try:
            if not llm.available():
                with db.connect() as con:
                    st = con.execute("SELECT status, status_source FROM contacts WHERE email=?", (e,)).fetchone()
                if st and st["status_source"] != "manual" and st["status"] in ("null", "email_sent", "followup_sent"):
                    sheets.set_status([e], "replied", source="auto")
                with db.connect() as con:
                    con.execute("UPDATE messages SET analyzed=1 WHERE contact_email=? AND direction='in'", (e,))
                return e, None, None
            return e, analyze(e), None
        except Exception as exc:  # noqa: BLE001
            return e, None, str(exc)

    with ThreadPoolExecutor(max_workers=4) as pool:
        for e, res, err in pool.map(one, emails):
            if err:
                failed += 1
                log(f"  {e}: failed ({err[:160]})")
                continue
            done += 1
            if res:
                if res.get("status_changed"):
                    changes[res["status_changed"]] = changes.get(res["status_changed"], 0) + 1
                log(f"  {e}: {res.get('category')} / {res.get('sentiment')} - {res.get('summary', '')[:120]}")
    with db.connect() as con:
        delivery.refresh(con)
    log(f"Analyzed {done}, failed {failed}. Status changes: {json.dumps(changes) if changes else 'none'}")
    return {"analyzed": done, "failed": failed, "changes": changes}
