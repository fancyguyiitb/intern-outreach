"""python -m applier <setup|apply|answers|status>"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from radar.roles import degree_gated, is_internship

from . import config, llm, profile
from .brain import Brain, SkipApplication, ask_user, canon_for
from .store import Store

SHEET = config.ROOT / "sheets" / "Intern_Applications.csv"


def _out(msg: str = ""):
    print(msg, flush=True)


# ---------------------------------------------------------------------------- setup
def cmd_setup(a):
    store = Store()
    prof = profile.load() if config.PROFILE.exists() and not a.rebuild else profile.build()
    _out("\nYour profile (from resume.pdf). Press Enter to keep a value, or type a new one.\n")
    for key, label in profile.FIELDS:
        cur = prof.get(key, "")
        try:
            new = input(f"  {label} [{cur}]: ").strip()
        except EOFError:
            new = ""
        if new:
            prof[key] = "" if new == "-" else new
    profile.save(prof)
    _out(f"\nSaved {config.PROFILE}")
    Brain(store, prof, "", interactive=True).setup_questions(only_missing=not a.all)
    _out("\nSetup done. Run: python -m applier apply")


def ensure_profile(store: Store) -> dict:
    if not config.PROFILE.exists():
        _out("No profile yet: running setup first.")
        cmd_setup(argparse.Namespace(rebuild=True, all=False))
    return profile.derived(profile.load())


# ---------------------------------------------------------------------------- queue
def remote_rank(row: dict, home: str) -> int:
    """0 remote and open to you, 1 remote with no stated limit, 2 remote for another country, 3 on-site."""
    rem = (row.get("Remote") or "").lower()
    if not rem:
        return 3
    if "anywhere" in rem or (home and home.lower() in rem):
        return 0
    return 1 if rem == "remote" else 2


def load_queue(a, store: Store, prof: dict | None = None) -> list[dict]:
    if a.url:
        return [{"Apply_Link": a.url, "Company": a.company or "", "Role": "", "Location": "", "Region": ""}]
    if not SHEET.exists():
        sys.exit("sheets/Intern_Applications.csv not found: run the crawler + export first")
    with SHEET.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    regions = {r.strip().upper() for r in a.region.split(",")} if a.region else None
    answers_changed = store.answers_changed_at()
    home = (prof or {}).get("country", "")
    day_ago = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = []
    for r in rows:
        link, role = r.get("Apply_Link") or "", r.get("Role") or ""
        if r.get("Type") != "Posting" or (r.get("Status") or "").strip():
            continue
        if not any(d in link for d in config.SUPPORTED_ATS):
            continue
        # the sheet holds tech roles only; here also drop full-time new-grad jobs and PhD/MBA-only roles
        if not is_internship(role) or degree_gated(role):
            continue
        if a.remote and not r.get("Remote"):
            continue
        if remote_rank(r, home) == 2 and not a.any_remote:
            continue  # remote, but only for residents of another country
        if regions and (r.get("Region") or "").upper() not in regions:
            continue
        if a.company and a.company.lower() not in (r.get("Company") or "").lower():
            continue
        prev = store.application(link)
        st = prev["status"] if prev else ""
        if st in ("applied", "closed", "skipped", "unconfirmed"):
            continue
        if a.pending and st != "needs_input":
            continue
        if a.watch and st == "needs_input" and not answers_changed > (prev["attempted_at"] or ""):
            continue  # still waiting on you: retried once you answer something new
        if a.watch and st == "failed" and (prev["attempted_at"] or "") > day_ago:
            continue  # failed in the last 24h: do not hammer it
        out.append(r)
    out.sort(key=lambda r: r.get("First_Seen") or "", reverse=True)  # newest first...
    out.sort(key=lambda r: remote_rank(r, home))                     # ...within remote-first groups
    return out[: a.limit] if a.limit else out


def update_sheet():
    """Re-export the internship sheet; it pulls statuses from the applications table."""
    try:
        from radar.db import DB
        from radar.sheets import write_internships
        write_internships(DB())
    except Exception as e:
        _out(f"  (sheet not updated: {e})")


# ---------------------------------------------------------------------------- application record
CONTACT_COLS = ("Contact_Name", "Contact_Title", "Contact_Email", "Contact_LinkedIn", "Hiring_Email", "Careers_Page", "Website")


def write_record(job: dict, status: str, detail: str, answers: dict) -> Path:
    """One Markdown file per submitted application: what was sent, to whom, and who to follow up with."""
    ctx = job.get("_ctx") or {}
    slug = ctx.get("slug") or "job"
    day = date.today().isoformat()
    path = config.ARTIFACTS / "records" / f"{day}-{slug}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f"# {job.get('Company', '')}: {job.get('Role', '')}", "",
        f"- Status: {status} on {day} ({detail})",
        f"- Posting: {job.get('Apply_Link', '')}",
        f"- Location: {job.get('Location', '')}" + (f" | {job['Remote']}" if job.get("Remote") else ""),
    ]
    if job.get("About"):
        lines.append(f"- About: {job['About']}")
    contact = [(c, job.get(c)) for c in CONTACT_COLS if job.get(c)]
    lines += ["", "## Contact", ""] + ([f"- {c.replace('_', ' ')}: {v}" for c, v in contact] or ["- none found yet"])
    lines += ["", "## What was submitted", ""]
    for q, ans in answers.items():
        text = ", ".join(ans) if isinstance(ans, list) else str(ans)
        if "\n" in text or len(text) > 120:
            lines += ["", f"**{q}**", "", text, ""]
        else:
            lines.append(f"- **{q}**: {text}")
    lines.append("- **Resume**: resume.pdf")
    if ctx.get("letter"):
        lines += ["", "## Cover letter", "", ctx["letter"]]
    shots = sorted(config.ARTIFACTS.glob(f"{slug}-*.png"))
    if shots:
        lines += ["", "## Screenshots", ""] + [f"- ../{s.name}" for s in shots]
    if ctx.get("description"):
        lines += ["", "## Job description (as posted)", "", ctx["description"][:6000]]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------------------- unattended helpers
def alert(msg: str):
    """Beep and print a line that stands out in a scrolling log."""
    _out(f"\a\n   >>> {msg}\n   >>> answer later with:  python -m applier apply --pending\n")


def wait_for_captcha(br, job: dict, seconds: int = 180) -> str:
    """Give the user a few minutes to solve a CAPTCHA in the window. Never solved automatically.
    Returns 'applied' (the form went through), 'solved' (challenge gone, submit again) or 'timeout'."""
    from .browser import SUCCESS_RE
    _out(f"\a\n   >>> CAPTCHA on {job.get('Company')}: solve it in the browser window within {seconds // 60} min\n")
    gone = 0
    for _ in range(seconds // 2):
        br.page.wait_for_timeout(2000)
        try:
            if SUCCESS_RE.search(br.page.inner_text("body")[:20000]):
                return "applied"
        except Exception:
            pass
        gone = gone + 1 if not br.captcha_present() else 0
        if gone >= 2:
            return "solved"
    return "timeout"


# ---------------------------------------------------------------------------- apply one
def _snapshot(fields: list[dict]) -> dict:
    return {f["id"]: (f["label"], f["kind"], f.get("value") or "") for f in fields}


def apply_one(br, brain: Brain, store: Store, job: dict, a) -> tuple[str, str, dict]:
    link = job["Apply_Link"]
    info = br.open_job(link)
    if info.get("closed"):
        return "closed", "posting closed", {}
    if info.get("no_form"):
        return "failed", "application form did not load", {}
    jd = {"company": job.get("Company"), "role": job.get("Role"), "location": job.get("Location"), "description": info["description"]}
    slug = re.sub(r"[^a-z0-9]+", "-", f"{jd['company']}-{jd['role']}".lower()).strip("-")[:60] or "job"
    files = {"resume": config.RESUME}
    job["_ctx"] = ctx = {"slug": slug, "description": info["description"], "letter": "", "url": link}
    done: dict[str, dict] = {}
    for _pass in range(3):  # later passes catch follow-up questions revealed by earlier answers
        fields = [f for f in br.fields() if f["id"] not in done]
        if not fields:
            break
        plan = brain.plan(fields, jd)
        if any(p["answer"] == "cover_letter" for p in plan):
            letter = brain.cover_letter(jd)
            if letter:
                ctx["letter"] = letter
                files["cover_letter"] = br.text_to_pdf(letter, config.ARTIFACTS / f"{slug}-cover-letter.pdf")
        for item in plan:
            ok = br.fill(item, files)
            mark = "ok " if ok else "ERR"
            ans = item["answer"] if not isinstance(item["answer"], str) or len(item["answer"]) < 70 else item["answer"][:67] + "..."
            _out(f"   {mark} [{item['source']:7}] {item['field']['label'][:60]:60} = {ans}" + (f"  ({item.get('error')})" if not ok and item.get("error") else ""))
            done[item["field"]["id"]] = item
        for f in fields:
            done.setdefault(f["id"], {"field": f, "answer": None, "source": "skip"})
        br.page.wait_for_timeout(800)

    final = br.fields()
    missing = [f["label"][:80] for f in final if f["required"] and not f.get("value") and f["kind"] != "file"]
    answers = {i["field"]["label"]: i["answer"] for i in done.values() if i.get("answer") not in (None, "") and i["field"]["kind"] != "file"}
    br.screenshot(f"{slug}-filled")
    if missing:
        _out(f"   ! still empty and required: {missing}")
    if a.dry_run:
        return "dry_run", f"filled {len(answers)} fields; missing {len(missing)}", answers

    unattended = a.watch
    if missing and unattended:
        # do not block the loop: park it, tell the user, retry once they have answered
        alert(f"needs your input ({job.get('Company')}): " + "; ".join(m[:60] for m in missing))
        return "needs_input", "; ".join(m[:70] for m in missing)[:400], answers
    if unattended and br.captcha_present():
        if wait_for_captcha(br, job) != "solved":
            return "needs_input", "CAPTCHA was not solved in time", answers

    # review / auto-submit
    needs_human = bool(missing) or (br.captcha_present() and not unattended) or not a.auto
    if needs_human:
        before = _snapshot(final)
        _out("\n   Review the form in the browser. Edit anything there; I will learn from your changes.")
        cmd = input("   [Enter] submit   s = skip   q = quit > ").strip().lower()
        if cmd == "q":
            raise KeyboardInterrupt
        if cmd == "s":
            return "skipped", "skipped at review", answers
        after = _snapshot(br.fields())
        for fid, (label, kind, val) in after.items():
            old = before.get(fid, (label, kind, ""))[2]
            if val and val != old and kind not in ("file",) and len(val) < 2000:
                store.remember(label, val, "edit")
                c = canon_for(label)
                if c:
                    store.remember(c[2], val, "edit", key=f"canon:{c[0]}")
                answers[label] = val
                _out(f"   learned: {label[:60]} = {val[:60]}")
    for attempt in range(3):
        status, detail = br.submit()
        if status == "applied":
            br.screenshot(f"{slug}-submitted")
            return "applied", detail, answers
        if status == "captcha":
            if unattended:
                got = wait_for_captcha(br, job)
                if got == "applied":
                    br.screenshot(f"{slug}-submitted")
                    return "applied", "submitted after CAPTCHA", answers
                if got != "solved":
                    return "needs_input", "CAPTCHA was not solved in time", answers
                continue
            input("   Solve the CAPTCHA in the browser, then press Enter > ")
            continue
        if status == "invalid" and unattended:
            br.screenshot(f"{slug}-rejected")
            alert(f"form rejected some answers ({job.get('Company')}): {detail}")
            return "needs_input", f"form rejected: {detail}", answers
        if status == "unknown" and unattended:
            # never click submit twice blind: it may have gone through. Marked so it is not re-sent.
            br.screenshot(f"{slug}-unconfirmed")
            return "unconfirmed", f"{detail}; see data/applications/{slug}-unconfirmed.png", answers
        if status == "invalid":
            _out(f"   form reported problems: {detail}")
            cmd = input("   Fix them in the browser, then [Enter] to submit again, or s to skip > ").strip().lower()
            if cmd == "s":
                return "skipped", f"invalid: {detail}", answers
            continue
        _out(f"   {detail}")
        cmd = input("   Did it go through? y = yes (mark applied), Enter = try submit again, s = skip > ").strip().lower()
        if cmd == "y":
            return "applied", "confirmed by user", answers
        if cmd == "s":
            return "skipped", detail, answers
    return "failed", "could not confirm submission", answers


# ---------------------------------------------------------------------------- commands
def cmd_apply(a):
    if a.watch:
        a.auto = True
        if a.url:
            sys.exit("--watch works through the sheet; drop --url")
        if a.dry_run:
            sys.exit("--watch submits for real; use --dry-run without --watch")
    store = Store()
    prof = ensure_profile(store)
    if not llm.available():
        _out("Note: OPENAI_API_KEY is not set, so essays and open questions cannot be written for you"
             + (" and those postings will wait for you (--pending)." if a.watch else "; they will be asked in the terminal."))
    from .browser import Browser
    brain = Brain(store, prof, profile.resume_text(), interactive=not (a.no_ask or a.watch))
    br = None
    tally: dict[str, int] = {}
    try:
        while True:
            if a.watch:
                update_sheet()  # pull in whatever the crawler found since the last round
            queue = load_queue(a, store, prof)
            if a.watch and store.submitted_today() >= config.DAILY_CAP:
                queue = []
                _out(f"\nDaily cap reached ({config.DAILY_CAP} submissions, APPLY_DAILY_CAP). Resuming tomorrow.")
            if queue:
                n_remote = sum(1 for j in queue if j.get("Remote"))
                mode = "watch (auto-submit, never blocks)" if a.watch else ("auto-submit" if a.auto else "review before submit")
                _out(f"\n{len(queue)} postings queued ({n_remote} remote, remote first). Mode: {mode}{' (dry run)' if a.dry_run else ''}.")
            elif not a.watch:
                _out("Nothing to apply to (all postings have a Status, or none match the filters).")
                return
            for n, job in enumerate(queue, 1):
                if a.watch and store.submitted_today() >= config.DAILY_CAP:
                    break
                tag = f" [{job['Remote']}]" if job.get("Remote") else ""
                _out(f"\n[{n}/{len(queue)}] {job.get('Company')} - {job.get('Role')}{tag}\n   {job['Apply_Link']}")
                if br is None:
                    br = Browser(headless=a.headless)
                try:
                    status, detail, answers = apply_one(br, brain, store, job, a)
                except SkipApplication:
                    status, detail, answers = "skipped", "skipped by user", {}
                except Exception as e:
                    status, detail, answers = "failed", f"{type(e).__name__}: {str(e).splitlines()[0][:200]}", {}
                    if re.search(r"closed|crash|disconnected", str(e), re.I):  # window closed: start a fresh one
                        try:
                            br.close()
                        except Exception:
                            pass
                        br = None
                _out(f"   => {status}: {detail}")
                tally[status] = tally.get(status, 0) + 1
                if status != "dry_run":
                    rec = None
                    if status in ("applied", "unconfirmed"):
                        rec = write_record(job, status, detail, answers)
                        _out(f"   record: {rec}")
                    store.log_application(job["Apply_Link"], job.get("Company", ""), job.get("Role", ""), status, detail, answers,
                                          record=str(rec.relative_to(config.ROOT)).replace(chr(92), "/") if rec else None)
                    update_sheet()
                if a.watch and status in ("applied", "unconfirmed"):
                    time.sleep(config.GAP_SEC)  # pace submissions
            if not a.watch:
                break
            _out(f"\n{time.strftime('%H:%M')} so far: {tally}. Checking for new postings in {config.WATCH_MIN} min (Ctrl+C to stop).")
            time.sleep(config.WATCH_MIN * 60)
    except KeyboardInterrupt:
        _out("\nStopping.")
    finally:
        if br:
            br.close()
    _out(f"\nDone: {tally}")
    waiting = store.conn.execute("SELECT COUNT(*) FROM applications WHERE status='needs_input'").fetchone()[0]
    if waiting:
        _out(f"{waiting} application(s) wait for your input: python -m applier apply --pending")


def cmd_answers(a):
    store = Store()
    if a.forget:
        _out(f"forgot {store.forget(a.forget)} answer(s)")
        return
    if a.set:
        q, ans = a.set
        c = canon_for(q)
        store.remember(q, ans, "user", key=f"canon:{c[0]}" if c else None)
        _out("saved")
        return
    for r in store.all_answers(limit=1000):
        _out(f"  {r['id']:4} [{r['source']:6}] {r['question'][:70]:70} = {r['answer'][:60]}")


def cmd_status(a):
    store = Store()
    for r in store.conn.execute("SELECT status, COUNT(*) n FROM applications GROUP BY status"):
        _out(f"  {r['status']:12} {r['n']}")
    _out("")
    for r in store.conn.execute("SELECT * FROM applications ORDER BY attempted_at DESC LIMIT 15"):
        _out(f"  {r['attempted_at'][:16]} {r['status']:9} {r['company'][:24]:24} {r['role'][:40]:40} {r['detail'][:50]}")


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(prog="applier", description="Fill and submit internship applications in a visible browser.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("setup", help="confirm your profile and answer the one-time questions")
    p.add_argument("--rebuild", action="store_true", help="re-read resume.pdf instead of the saved profile")
    p.add_argument("--all", action="store_true", help="re-ask the one-time questions even if answered")
    p.set_defaults(fn=cmd_setup)

    p = sub.add_parser("apply", help="apply to postings from sheets/Intern_Applications.csv")
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--auto", action="store_true", default=config.AUTO_SUBMIT, help="submit without review when nothing is missing")
    p.add_argument("--url", help="apply to one posting URL instead of the sheet")
    p.add_argument("--company", help="only postings whose company contains this text")
    p.add_argument("--region", help="e.g. US or EU,UK")
    p.add_argument("--dry-run", action="store_true", help="fill forms but never submit")
    p.add_argument("--no-ask", action="store_true", help="never prompt; leave unknown fields empty (use with --dry-run)")
    p.add_argument("--headless", action="store_true", help="hide the browser (testing only)")
    p.add_argument("--watch", action="store_true",
                   help="run forever: auto-submit, re-read the sheet every APPLY_WATCH_MIN, park anything that needs you")
    p.add_argument("--remote", action="store_true", help="only remote postings")
    p.add_argument("--any-remote", action="store_true",
                   help="also remote roles limited to another country (skipped by default: you are not eligible)")
    p.add_argument("--pending", action="store_true", help="only the postings parked because they need your input")
    p.set_defaults(fn=cmd_apply)

    p = sub.add_parser("answers", help="list, set or forget learned answers")
    p.add_argument("--forget", metavar="ID")
    p.add_argument("--set", nargs=2, metavar=("QUESTION", "ANSWER"))
    p.set_defaults(fn=cmd_answers)

    p = sub.add_parser("status", help="application counts and recent attempts")
    p.set_defaults(fn=cmd_status)

    a = ap.parse_args(argv)
    a.fn(a)
