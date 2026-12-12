"""The tracker's bridge to the contact finder: read its DB, write only control rows / profile / settings."""
from __future__ import annotations

import asyncio
import json

import pytest
import yaml

from tracker import enricher_bridge as fb


@pytest.fixture
def finder(tmp_path, monkeypatch):
    data = tmp_path / "enricher"
    data.mkdir()
    for name, val in {"DATA": data, "DB": data / "enricher.db", "PROFILE": data / "profile.yaml",
                      "LOCAL_SETTINGS": data / "settings.local.yaml", "SUPERVISOR_LOG": tmp_path / "sup.log"}.items():
        monkeypatch.setattr(fb, name, val)
    return data


def _make_db(path):
    from enricher.db import Database, now_iso

    async def go():
        db = await Database(path).open()
        ts = now_iso()
        cid = await db.execute("INSERT INTO companies(name,domain,status,sources,extra,created_at,updated_at) VALUES('Acme','acme.in','classified','[]','{}',?,?)", (ts, ts))
        pid = await db.execute("INSERT INTO people(company_id,full_name,first_name,last_name,title,role_bucket,source_url,origin,created_at,updated_at) "
                               "VALUES(?,'Priya Sharma','priya','sharma','CTO','cto','https://acme.in/team','site',?,?)", (cid, ts, ts))
        await db.execute("INSERT INTO contacts(person_id,company_id,email,contact_type,origin,state,evidence_level,created_at,updated_at) "
                         "VALUES(?,?,'priya.sharma@acme.in','person','pattern_guess','exported','L3',?,?)", (pid, cid, ts, ts))
        await db.execute("INSERT INTO contacts(company_id,email,contact_type,origin,state,evidence_level,created_at,updated_at) "
                         "VALUES(?,'x@acme.in','person','pattern_guess','parked','L5',?,?)", (cid, ts, ts))
        await db.close()

    asyncio.run(go())


def test_overview_without_database(finder):
    ov = fb.overview()
    assert ov["db"] is False and ov["running"] is False


def test_overview_counts_and_not_running(finder):
    _make_db(fb.DB)
    ov = fb.overview()
    assert ov["db"] and not ov["running"]
    assert ov["levels"] == {"L3": 1, "L5": 1} and ov["contacts"] == {"exported": 1, "parked": 1}
    assert [s["stage"] for s in ov["stages"]][0] == "discover" and "export" in ov["actions"]


def test_contacts_views_and_actions(finder):
    _make_db(fb.DB)
    v = fb.contacts("verified")
    assert v["total"] == 1 and v["rows"][0]["full_name"] == "Priya Sharma" and v["counts"]["parked"] == 1
    assert fb.contacts("parked")["rows"][0]["email"] == "x@acme.in"
    assert fb.contacts("all", q="priya")["total"] == 1
    cid = v["rows"][0]["id"]
    fb.contact_action(cid, "suppress")
    assert fb.contacts("suppressed")["total"] == 1
    parked = fb.contacts("parked")["rows"][0]["id"]
    fb.contact_action(parked, "recheck")
    con = fb.connect()
    assert con.execute("SELECT status FROM jobs WHERE stage='verify' AND entity_id=?", (parked,)).fetchone()[0] == "queued"
    con.close()
    with pytest.raises(ValueError):
        fb.contact_action(parked, "delete")


def test_pause_discover_and_stop_write_control_rows(finder):
    _make_db(fb.DB)
    fb.set_paused("verify", True)
    fb.set_paused("all", True)
    fb.discover_now("contacts_sheet")
    fb.stop_pipeline()
    con = fb.connect()
    meta = {r["key"]: r["value"] for r in con.execute("SELECT key, value FROM meta")}
    assert json.loads(meta["control:paused_stages"]) == {"verify": True} and meta["control:paused_all"] == "1"
    assert meta["control:shutdown"] == "1"
    assert con.execute("SELECT entity_id, status FROM jobs WHERE stage='discover'").fetchone()[:] == (7, "queued")
    con.close()
    with pytest.raises(ValueError):
        fb.set_paused("nope", True)
    with pytest.raises(ValueError):
        fb.discover_now("linkedin")


def test_settings_are_validated_and_saved_locally(finder):
    out = fb.save_settings({"search.max_queries_per_day": 450, "smtp.mode": "auto", "concurrency.people": 6, "ui.autostart_pipeline": True})
    assert out["search.max_queries_per_day"] == 450 and out["concurrency.people"] == 6 and out["ui.autostart_pipeline"] is True
    saved = yaml.safe_load(fb.LOCAL_SETTINGS.read_text(encoding="utf-8"))
    assert saved["search"]["max_queries_per_day"] == 450 and saved["concurrency"]["people"] == 6
    for bad in ({"budgets.openai_monthly_usd": 9999}, {"smtp.mode": "always"}, {"llm.default_model": "x"}, {"search.brave_daily_max": 500}, {"proof.min_examples": 0}):
        with pytest.raises(ValueError):
            fb.save_settings(bad)


def test_profile_is_normalised(finder):
    fb.save_profile({"roles": [" AI Intern ", ""], "contact_targets": {"startup": ["founder", "hacker", "cto"]}, "max_contacts_per_company": 999,
                     "include_no_opening_companies": 0})
    p = fb.profile_view()
    assert p["roles"] == ["AI Intern"] and p["contact_targets"]["startup"] == ["founder", "cto"]
    assert p["max_contacts_per_company"] == 50 and p["include_no_opening_companies"] is False and "recruiter" in p["buckets"]


def test_unknown_action_is_refused(finder):
    with pytest.raises(ValueError):
        fb.run_action("rm -rf", print, lambda: False)
