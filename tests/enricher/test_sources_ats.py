import json
from datetime import datetime

import respx

from enricher.ats import clients
from enricher.ats.detect import API_ATS, detect, find_in_links
from enricher.net.fetcher import Fetcher
from enricher.sources.jobboards.internshala import parse_listing
from enricher.sources.jobboards.relative_dates import IST, parse_relative
from enricher.sources.seed_csv import guess_mapping, read_seed
from enricher.sources.yc import batch_year

ATS_URLS = [
    ("https://boards.greenhouse.io/razorpaysoftwareprivatelimited", ("greenhouse", "razorpaysoftwareprivatelimited")),
    ("https://job-boards.greenhouse.io/acme/jobs/123", ("greenhouse", "acme")),
    ("https://boards.eu.greenhouse.io/acme", ("greenhouse", "acme")),
    ("https://jobs.lever.co/cred/af4cc539", ("lever", "cred")),
    ("https://jobs.eu.lever.co/acme", ("lever", "acme")),
    ("https://jobs.ashbyhq.com/openai", ("ashby", "openai")),
    ("https://jobs.ashbyhq.com/acme.ai/uuid", ("ashby", "acme.ai")),
    ("https://apply.workable.com/zomato/", ("workable", "zomato")),
    ("https://jobs.workable.com/acme", ("workable", "acme")),
    ("https://acme.wd3.myworkdayjobs.com/en-US/External", ("workday", "acme")),
    ("https://ripiktechnologyprivatelimited.keka.com/careers/", ("keka", "ripiktechnologyprivatelimited")),
    ("https://acme.keka.com/careers/jobdetails/1", ("keka", "acme")),
    ("https://acme.zohorecruit.com/jobs/Careers", ("zohorecruit", "acme")),
    ("https://acme.zohorecruit.in/jobs/Careers/123", ("zohorecruit", "acme")),
    ("https://acme.darwinbox.in/ms/candidate/careers", ("darwinbox", "acme")),
    ("https://acme.freshteam.com/jobs", ("freshteam", "acme")),
    ("https://careers.smartrecruiters.com/Acme", ("smartrecruiters", "Acme")),
    ("https://acme.recruitee.com/", ("recruitee", "acme")),
    ("https://acme.bamboohr.com/careers", ("bamboohr", "acme")),
    ("https://ats.rippling.com/acme/jobs", ("rippling", "acme")),
    ("https://acme.notion.site/Careers-abc", ("notion", "acme")),
    ("https://acme.in/careers", None),
    ("https://boards.greenhouse.io/embed/job_board?for=acme", None),
]


def test_ats_detection_over_real_patterns():
    assert len(ATS_URLS) >= 15
    for url, expected in ATS_URLS:
        assert detect(url) == expected, url
    hit = find_in_links(["https://acme.in/about", "https://acme.keka.com/careers/", "https://jobs.lever.co/acme"])
    assert hit[0] == "lever"  # API-backed systems win
    assert "lever" in API_ATS


async def _fetcher(settings):
    return Fetcher(settings, None)


@respx.mock
async def test_ats_clients_parse_fixture_shapes(settings, fixtures):
    f = await _fetcher(settings)
    fx = fixtures / "ats"
    respx.get("https://boards-api.greenhouse.io/v1/boards/stripe/jobs").respond(200, json=json.loads((fx / "greenhouse_jobs.json").read_text(encoding="utf-8")), headers={"content-type": "application/json"})
    respx.get("https://api.lever.co/v0/postings/cred?mode=json").respond(200, json=json.loads((fx / "lever_postings.json").read_text(encoding="utf-8")), headers={"content-type": "application/json"})
    respx.get("https://api.ashbyhq.com/posting-api/job-board/ramp?includeCompensation=false").respond(200, json=json.loads((fx / "ashby_board.json").read_text(encoding="utf-8")), headers={"content-type": "application/json"})
    respx.get("https://apply.workable.com/api/v1/widget/accounts/zomato").respond(200, json=json.loads((fx / "workable_widget.json").read_text(encoding="utf-8")), headers={"content-type": "application/json"})
    gh = await clients.greenhouse(f, "stripe")
    assert len(gh) == 5 and gh[0].url.startswith("https://") and gh[0].source == "ats:greenhouse" and gh[0].location
    lv = await clients.lever(f, "cred")
    assert len(lv) == 4 and lv[0].title and lv[0].posted_at and lv[0].source == "ats:lever"
    ab = await clients.ashby(f, "ramp")
    assert len(ab) == 4 and ab[0].url and ab[0].is_remote in (True, False, None)
    assert await clients.workable(f, "zomato") is None  # empty feed -> HTML fallback
    await f.aclose()


def test_internshala_parser_fixture(fixtures):
    html = (fixtures / "internshala_listing.html").read_text(encoding="utf-8")
    rows = parse_listing(html, "https://internshala.com/internships/python-django-internship/")
    assert len(rows) >= 5
    for r in rows:
        assert r.company and r.title and r.url.startswith("https://internshala.com/")
        assert r.is_internship
    assert any(r.skills for r in rows) and any(r.location for r in rows)
    # no recruiter data is ever collected
    assert not any(hasattr(r, "recruiter") for r in rows)


def test_relative_dates():
    now = datetime(2026, 12, 11, 12, 0, tzinfo=IST)
    assert parse_relative("Posted 3 days ago", now) == "2026-12-08"
    assert parse_relative("Today", now) == "2026-12-11"
    assert parse_relative("Yesterday", now) == "2026-12-10"
    assert parse_relative("2 weeks ago", now) == "2026-11-27"
    assert parse_relative("1 month ago", now) == "2026-11-11"
    assert parse_relative("Just now", now) == "2026-12-11"
    assert parse_relative("30+ days ago", now) == "2026-11-11"
    assert parse_relative(None) is None and parse_relative("whenever") is None


def test_yc_batch_year():
    assert batch_year("Winter 2021") == 2021 and batch_year("Fall 2026") == 2026 and batch_year("W19") == 2019 and batch_year("") is None


def test_seed_csv_mapping_and_report(tmp_path):
    p = tmp_path / "seed.csv"
    p.write_text("﻿Company ,Name,Email,Status,Whatever\nAcme Labs,Priya Sharma,priya.sharma@acme.in,null,x\nAcme Labs,Rohit Gupta,rohit.gupta@acme.in,,y\n"
                 "Globex,,hello@gmail.com,,\nIITian Corp,Stu Dent,stu@iitb.ac.in,,\n,Nobody,x@y.in,,\n", encoding="utf-8")
    mapping, unmapped = guess_mapping(["Company ", "Name", "Email", "Status", "Whatever"])
    assert mapping == {"company": "Company ", "name": "Name", "email": "Email"} and set(unmapped) == {"Status", "Whatever"}
    comps, rep = read_seed(p)
    assert rep["rows"] == 5 and rep["companies"] == 3 and rep["emails"] == 2 and rep["skipped_rows"] == 1
    assert next(c for c in comps if c.name == "IITian Corp").known_emails == []  # college address: no evidence, no domain hint
    acme = next(c for c in comps if c.name == "Acme Labs")
    assert acme.domain is None and acme.notes["seed_domain"] == "acme.in" and len(acme.known_emails) == 2 and acme.known_emails[0]["kind"] == "personal"
    globex = next(c for c in comps if c.name == "Globex")
    assert globex.domain is None and globex.known_emails == []  # free-mail never counts as a company domain
