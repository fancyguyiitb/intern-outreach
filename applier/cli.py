"""python -m applier <setup|apply|answers|status>"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from datetime import date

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
def load_queue(a, store: Store) -> list[dict]:
    if a.url:
        return [{"Apply_Link": a.url, "Company": a.company or "", "Role": "", "Location": "", "Region": ""}]
    if not SHEET.exists():
        sys.exit("sheets/Intern_Applications.csv not found: run the crawler + export first")
    with SHEET.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    regions = {r.strip().upper() for r in a.region.split(",")} if a.region else None
    out = []
    for r in rows:
        link = r.get("Apply_Link") or ""
        if r.get("Type") != "Posting" or (r.get("Status") or "").strip():
            continue
        if not any(d in link for d in config.SUPPORTED_ATS):
            continue
        if regions and (r.get("Region") or "").upper() not in regions:
            continue
        if a.company and a.company.lower() not in (r.get("Company") or "").lower():
            continue
        prev = store.application(link)
        if prev and prev["status"] in ("applied", "closed", "skipped"):
            continue
        out.append(r)
    return out[: a.limit] if a.limit else out


def update_sheet():
    """Re-export the internship sheet; it pulls statuses from the applications table."""
    try:
        from radar.db import DB
        from radar.sheets import write_internships
        write_internships(DB())
    except Exception as e:
        _out(f"  (sheet not updated: {e})")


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
    done: dict[str, dict] = {}
    for _pass in range(3):  # later passes catch follow-up questions revealed by earlier answers
        fields = [f for f in br.fields() if f["id"] not in done]
        if not fields:
            break
        plan = brain.plan(fields, jd)
        if any(p["answer"] == "cover_letter" for p in plan):
            letter = brain.cover_letter(jd)
            if letter:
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

    # review / auto-submit
    needs_human = bool(missing) or br.captcha_present() or not a.auto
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
            input("   Solve the CAPTCHA in the browser, then press Enter > ")
            continue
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
    store = Store()
    prof = ensure_profile(store)
    if not llm.available():
        _out("Note: OPENAI_API_KEY is not set, so essays and open questions will be asked in the terminal.")
    queue = load_queue(a, store)
    if not queue:
        _out("Nothing to apply to (all postings have a Status, or none match the filters).")
        return
    _out(f"{len(queue)} postings queued. Mode: {'auto-submit' if a.auto else 'review before submit'}{' (dry run)' if a.dry_run else ''}.")
    from .browser import Browser
    br = Browser(headless=a.headless)
    brain = Brain(store, prof, profile.resume_text(), interactive=not a.no_ask)
    tally: dict[str, int] = {}
    try:
        for n, job in enumerate(queue, 1):
            _out(f"\n[{n}/{len(queue)}] {job.get('Company')} - {job.get('Role')}\n   {job['Apply_Link']}")
            try:
                status, detail, answers = apply_one(br, brain, store, job, a)
            except SkipApplication:
                status, detail, answers = "skipped", "skipped by user", {}
            except KeyboardInterrupt:
                _out("\nStopping.")
                break
            except Exception as e:
                status, detail, answers = "failed", f"{type(e).__name__}: {str(e).splitlines()[0][:200]}", {}
            _out(f"   => {status}: {detail}")
            tally[status] = tally.get(status, 0) + 1
            if status != "dry_run":
                store.log_application(job["Apply_Link"], job.get("Company", ""), job.get("Role", ""), status, detail, answers)
                update_sheet()
    finally:
        br.close()
    _out(f"\nDone: {tally}")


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
    p.set_defaults(fn=cmd_apply)

    p = sub.add_parser("answers", help="list, set or forget learned answers")
    p.add_argument("--forget", metavar="ID")
    p.add_argument("--set", nargs=2, metavar=("QUESTION", "ANSWER"))
    p.set_defaults(fn=cmd_answers)

    p = sub.add_parser("status", help="application counts and recent attempts")
    p.set_defaults(fn=cmd_status)

    a = ap.parse_args(argv)
    a.fn(a)
