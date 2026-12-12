import csv
import os

from enricher.db import now_iso
from enricher.export.csv_writer import COLUMNS, READY_COLUMNS, write_all
from enricher.export.sender_adapter import Event, SenderAdapter


async def _seed(db, *, email="priya.sharma@acme.in", state="ready", person=True):
    ts = now_iso()
    domain = email.rsplit("@", 1)[-1]
    row = await db.fetchone("SELECT id FROM companies WHERE domain=?", (domain,))
    if row:
        cid = row["id"]
    else:
        cid = await db.execute("INSERT INTO companies(name,domain,company_type,company_score,status,extra,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                               ("Acme Labs", domain, "startup", 0.7, "classified", '{"notes": {"amount": "$2M", "stage": "seed", "publisher": "entrackr"}}', ts, ts))
        await db.execute("INSERT INTO openings(company_id,title,url,is_internship,source,skills,role_match,first_seen,last_seen,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                         (cid, "Backend Intern", f"https://{domain}/jobs/1", 1, "internshala", '["Python","AWS"]', 0.8, ts, ts, ts, ts))
    pid = None
    if person:
        full = "Priya Sharma" if email.startswith("priya") else email.split("@")[0].title() + " Person"
        pid = await db.execute("INSERT INTO people(company_id,full_name,first_name,last_name,title,role_bucket,source_url,confidence,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                               (cid, full, full.split()[0].lower(), full.split()[-1].lower(), "CTO", "cto", f"https://{domain}/team", 0.8, ts, ts))
    ctid = await db.execute("INSERT INTO contacts(person_id,company_id,email,contact_type,origin,origin_url,state,verify_result,verified_at,priority,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                            (pid, cid, email, "person" if person else "published_generic", "pattern_guess", f"https://{domain}/contact", state, "valid" if state == "ready" else "unknown", ts, 0.66, ts, ts))
    return cid, pid, ctid


async def _level(db, email, level, canary=None):
    await db.execute("UPDATE contacts SET evidence_level=?, canary=? WHERE email=?", (level, canary, email))


async def test_csv_writer_columns_and_sheet_status_preserved(settings, db):
    await _seed(db)
    await _level(db, "priya.sharma@acme.in", "L1")
    await _seed(db, email="parked@acme.in", state="parked")
    await _level(db, "parked@acme.in", "L5")
    res = await write_all(settings, db)
    assert res["connections_written"] and res["sheet_added"] == 1
    with settings.connections_csv.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert list(rows[0].keys()) == COLUMNS and rows[0]["email"] == "priya.sharma@acme.in" and rows[0]["state"] == "exported"
    assert rows[0]["evidence_level"] == "L1" and rows[1]["state"] == "parked"
    assert "Raised $2M" in rows[0]["personalization_hooks"] and "Backend Intern" in rows[0]["personalization_hooks"]
    with settings.ready_csv.open(encoding="utf-8-sig", newline="") as fh:
        sheet = list(csv.DictReader(fh))
    assert list(sheet[0].keys()) == READY_COLUMNS
    assert sheet == [{"Name": "Priya Sharma", "Company": "Acme Labs", "Email": "priya.sharma@acme.in", "Status": "null"}]
    # the emailer writes a Status; our next write keeps it and only appends new proven rows
    sheet[0]["Status"] = "email_sent"
    with settings.ready_csv.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=READY_COLUMNS)
        w.writeheader()
        w.writerows(sheet)
    await _seed(db, email="rohit@acme.in")
    await _level(db, "rohit@acme.in", "L4")
    res2 = await write_all(settings, db)
    assert res2["sheet_added"] == 1
    with settings.ready_csv.open(encoding="utf-8-sig", newline="") as fh:
        got = {r["Email"]: r["Status"] for r in csv.DictReader(fh)}
    assert got == {"priya.sharma@acme.in": "email_sent", "rohit@acme.in": "null"}


async def test_unproven_contacts_never_reach_the_sheet(settings, db):
    for i, lvl in enumerate(["L5", "L6", None]):
        await _seed(db, email=f"p{i}@acme.in")
        await _level(db, f"p{i}@acme.in", lvl)
    res = await write_all(settings, db)
    assert res["sheet_added"] == 0
    with settings.ready_csv.open(encoding="utf-8-sig", newline="") as fh:
        assert list(csv.DictReader(fh)) == []


async def test_canary_holds_then_releases_then_withdraws(settings, db):
    ts = now_iso()
    await db.execute("INSERT INTO email_patterns(domain,pattern,confirmed,created_at,updated_at) VALUES('beta.in','{first}.{last}',0,?,?)", (ts, ts))
    ids = []
    for i, prio in enumerate([0.9, 0.5, 0.4]):
        _, _, cid = await _seed(db, email=f"user{i}@beta.in")
        await db.execute("UPDATE contacts SET evidence_level='L3', priority=? WHERE id=?", (prio, cid))
        ids.append(cid)
    await write_all(settings, db)
    with settings.ready_csv.open(encoding="utf-8-sig", newline="") as fh:
        st = {r["Email"]: r["Status"] for r in csv.DictReader(fh)}
    assert st == {"user0@beta.in": "null", "user1@beta.in": "wait_canary", "user2@beta.in": "wait_canary"}
    # canary delivered -> domain confirmed -> the waiting rows become sendable
    await db.execute("UPDATE email_patterns SET confirmed=1 WHERE domain='beta.in'")
    res = await write_all(settings, db)
    assert res["status_flipped"] == 2
    with settings.ready_csv.open(encoding="utf-8-sig", newline="") as fh:
        st = {r["Email"]: r["Status"] for r in csv.DictReader(fh)}
    assert set(st.values()) == {"null"}
    # a contact that loses its proof before being emailed is withdrawn, never silently left as "null"
    await db.execute("UPDATE contacts SET state='parked', evidence_level='L5' WHERE id=?", (ids[2],))
    res = await write_all(settings, db)
    assert res["withdrawn"] == 1
    with settings.ready_csv.open(encoding="utf-8-sig", newline="") as fh:
        st = {r["Email"]: r["Status"] for r in csv.DictReader(fh)}
    assert st["user2@beta.in"] == "withdrawn" and st["user0@beta.in"] == "null"


async def test_locked_csv_is_skipped_not_fatal(settings, db, monkeypatch):
    await _seed(db)
    await _level(db, "priya.sharma@acme.in", "L1")
    real_replace = os.replace

    def locked(src, dst):
        if str(dst).endswith("connections.csv"):
            raise PermissionError("in use")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", locked)
    res = await write_all(settings, db)
    assert res["connections_written"] is False and res["sheet_written"] is True


def test_sender_adapter_reads_sheets_and_tracker_readonly(settings, tmp_path):
    sheet = tmp_path / "Company_DB.csv"
    sheet.write_text("﻿Name,Company,Email,Status\nPriya Sharma,Acme,priya.sharma@acme.in,email_sent\n", encoding="utf-8")
    import sqlite3

    tdb = tmp_path / "outreach.db"
    con = sqlite3.connect(tdb)
    con.executescript("CREATE TABLE contacts(email TEXT PRIMARY KEY, name TEXT, status TEXT, updated_at TEXT, last_reply_at TEXT);"
                      "CREATE TABLE messages(msgid TEXT, contact_email TEXT, direction TEXT, date TEXT, subject TEXT, bounce_kind TEXT, bounce_final INTEGER, bounce_detail TEXT);"
                      "INSERT INTO contacts VALUES('old@acme.in','Old Person','replied','2026-12-01T00:00:00','2026-12-01T00:00:00');"
                      "INSERT INTO messages VALUES('m1','gone@acme.in','bounce','2026-12-02T00:00:00','Delivery Status Notification','not_found',1,'550 5.1.1 does not exist');"
                      "INSERT INTO messages VALUES('m2','delay@acme.in','bounce','2026-12-02T00:00:00','Delay','other',0,'will retry');")
    con.commit()
    con.close()
    settings.export.dedupe_sheets = [str(sheet)]
    settings.export.tracker_db = str(tdb)
    SenderAdapter._cache = None
    a = SenderAdapter(settings)
    ex = a.existing_contacts(refresh=True)
    assert {"priya.sharma@acme.in", "old@acme.in"} <= ex.emails and ("priya sharma", "acme.in") in ex.name_domain
    events = a.pull_events(None)
    kinds = {(e.email, e.kind) for e in events}
    assert ("gone@acme.in", "bounce") in kinds and ("old@acme.in", "reply") in kinds
    assert not any(e.email == "delay@acme.in" for e in events)  # a delay notice is not a final bounce
    # read-only: the tracker file is untouched
    assert sqlite3.connect(tdb).execute("SELECT COUNT(*) FROM contacts").fetchone()[0] == 1


async def test_feedback_bounce_flow(settings, db):
    from enricher.stages.s9_feedback import apply_event

    class Ctx:  # the feedback stage only needs db
        pass

    ctx = Ctx()
    ctx.db = db
    ts = now_iso()
    await db.execute("INSERT INTO email_patterns(domain,pattern,confidence,created_at,updated_at) VALUES('acme.in','{first}.{last}',0.9,?,?)", (ts, ts))
    cid, pid, c1 = await _seed(db, email="a@acme.in")
    await db.execute("INSERT INTO contacts(company_id,email,contact_type,origin,state,verify_result,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                     (cid, "b@acme.in", "person", "pattern_guess", "ready", "valid", ts, ts))
    await db.execute("INSERT INTO contacts(company_id,email,contact_type,origin,state,verify_result,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                     (cid, "c@acme.in", "person", "pattern_guess", "ready", "valid", ts, ts))
    assert await apply_event(ctx, Event("a@acme.in", "bounce", "2026-12-02T00:00:00", "not_found: 550 5.1.1")) is True
    assert await apply_event(ctx, Event("a@acme.in", "bounce", "2026-12-02T00:00:00", "not_found: 550 5.1.1")) is False  # idempotent
    row = await db.fetchone("SELECT state FROM contacts WHERE email='a@acme.in'")
    assert row["state"] == "invalid"
    assert await db.fetchone("SELECT 1 FROM suppression WHERE email_or_domain='a@acme.in'")
    pat = await db.fetchone("SELECT confidence, bounce_count, verifier_reliable FROM email_patterns WHERE domain='acme.in'")
    assert pat["confidence"] == 0.65 and pat["bounce_count"] == 1 and pat["verifier_reliable"] == 1
    # second bounce at the domain -> unreliable; remaining un-exported ready contacts are parked
    await apply_event(ctx, Event("b@acme.in", "bounce", "2026-12-03T00:00:00", "not_found"))
    pat = await db.fetchone("SELECT verifier_reliable FROM email_patterns WHERE domain='acme.in'")
    assert pat["verifier_reliable"] == 0
    assert (await db.fetchone("SELECT state FROM contacts WHERE email='c@acme.in'"))["state"] == "parked"
    # a reply suppresses
    await apply_event(ctx, Event("c@acme.in", "reply", "2026-12-04T00:00:00", "tracker status=replied"))
    assert (await db.fetchone("SELECT state FROM contacts WHERE email='c@acme.in'"))["state"] == "suppressed"


async def test_export_stage_dedupes_against_sender(settings, db, tmp_path, monkeypatch):
    from enricher.queue import Job, Queue
    from enricher.stages import s8_score_export

    sheet = tmp_path / "Company_DB.csv"
    sheet.write_text("﻿Name,Company,Email,Status\nSomeone,Acme,dup@acme.in,email_sent\n", encoding="utf-8")
    settings.export.dedupe_sheets = [str(sheet)]
    settings.export.tracker_db = str(tmp_path / "missing.db")
    SenderAdapter._cache = None
    cid, pid, dup = await _seed(db, email="dup@acme.in")
    cid2, pid2, fresh = await _seed(db, email="fresh@acme.in")
    await db.execute("UPDATE contacts SET evidence_level='L3' WHERE id IN (?,?)", (dup, fresh))

    class Ctx:
        pass

    ctx = Ctx()
    ctx.settings, ctx.db, ctx.queue = settings, db, Queue(db, settings.queue)
    from enricher.config import load_profile

    ctx.profile = load_profile(settings)
    ctx.stats = {}
    ctx.bump = lambda k, n=1: None
    await s8_score_export.run(ctx, Job(1, "export", "contact", dup, 0, 0))
    await s8_score_export.run(ctx, Job(2, "export", "contact", fresh, 0, 0))
    assert (await db.fetchone("SELECT state, export_blocked FROM contacts WHERE id=?", (dup,)))["state"] == "suppressed"
    r = await db.fetchone("SELECT state, priority FROM contacts WHERE id=?", (fresh,))
    assert r["state"] == "ready" and 0 < r["priority"] <= 1


async def test_exported_contacts_are_not_deduped_against_the_tracker_that_imported_them(settings, db, tmp_path):
    """The tracker imports sheets/Enriched_Contacts.csv; the finder must not then call its own rows duplicates."""
    import sqlite3

    from enricher.queue import Job, Queue
    from enricher.stages import s8_score_export

    tdb = tmp_path / "outreach.db"
    con = sqlite3.connect(tdb)
    con.executescript("CREATE TABLE contacts(email TEXT PRIMARY KEY, name TEXT, company TEXT, status TEXT, first_sent_at TEXT);"
                      "INSERT INTO contacts VALUES('mine@acme.in','Mine Person','Acme Labs','null',NULL);")
    con.commit()
    con.close()
    settings.export.tracker_db = str(tdb)
    SenderAdapter._cache = None
    cid, pid, ct = await _seed(db, email="mine@acme.in")
    await db.execute("UPDATE contacts SET state='exported', evidence_level='L3' WHERE id=?", (ct,))

    class Ctx:
        pass

    ctx = Ctx()
    ctx.settings, ctx.db, ctx.queue = settings, db, Queue(db, settings.queue)
    from enricher.config import load_profile

    ctx.profile = load_profile(settings)
    ctx.bump = lambda k, n=1: None
    await s8_score_export.run(ctx, Job(1, "export", "contact", ct, 0, 0))
    assert (await db.fetchone("SELECT state FROM contacts WHERE id=?", (ct,)))["state"] == "exported"
