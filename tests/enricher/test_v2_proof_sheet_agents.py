"""v2: proof ladder, contacts sheet, rule-based people, DuckDuckGo parsing, cross-process politeness."""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from enricher.db import now_iso
from enricher.verify import engine as engine_mod
from enricher.verify.engine import VerifyEngine
from enricher.verify.mx import MXResult
from enricher.verify.proof import assess, domain_evidence
from enricher.verify.smtp_probe import SmtpProber


class Ctx:
    """The few context attributes the proof code needs."""

    def __init__(self, settings, db):
        self.settings, self.db = settings, db
        self.prober = SmtpProber(settings, db)
        self.verifier = VerifyEngine(settings, db, self.prober)


@pytest.fixture
def ctx(settings, db, monkeypatch):
    async def fake_mx(domain, timeout=6.0):
        if domain.startswith("nomail"):
            return MXResult(domain, hosts=[], has_a=False, error="NXDOMAIN")
        return MXResult(domain, hosts=["127.0.0.1"])

    monkeypatch.setattr(engine_mod, "lookup_mx", fake_mx)
    return Ctx(settings, db)


async def _known(db, email, name, source="contacts_sheet"):
    await db.execute("INSERT OR IGNORE INTO known_emails(email,domain,full_name,kind,source,source_url,fetched_at) VALUES(?,?,?,?,?,?,?)",
                     (email, email.split("@")[1], name, "personal", source, "sheet:x#row=1", now_iso()))


async def _delivered(db, email, name, state="delivered"):
    await db.execute("INSERT OR REPLACE INTO delivered(email,domain,full_name,sent_at,state,checked_at) VALUES(?,?,?,?,?,?)",
                     (email, email.split("@")[1], name, now_iso(), state, now_iso()))


def _contact(email, origin="pattern_guess", ctype="person"):
    return {"email": email, "origin": origin, "contact_type": ctype, "origin_url": "https://acme.in/team"}


# ---------------------------------------------------------------------------------------------------------- evidence
async def test_three_agreeing_examples_prove_a_format(ctx):
    for e, n in [("priya.sharma@acme.in", "Priya Sharma"), ("rohit.gupta@acme.in", "Rohit Gupta"), ("anand.kumar@acme.in", "Anand Kumar")]:
        await _known(ctx.db, e, n)
    ev = await domain_evidence(ctx, "acme.in")
    assert ev.pattern == "{first}.{last}" and ev.examples == 3 and ev.agreement == 1.0 and ev.proven and not ev.confirmed


async def test_two_examples_are_not_enough_but_a_delivery_counts_double(ctx):
    await _known(ctx.db, "priya.sharma@acme.in", "Priya Sharma")
    await _known(ctx.db, "rohit.gupta@acme.in", "Rohit Gupta")
    ev = await domain_evidence(ctx, "acme.in")
    assert not ev.proven and "only 2" in ev.reason
    await _delivered(ctx.db, "meera.nair@acme.in", "Meera Nair")
    ev = await domain_evidence(ctx, "acme.in")
    assert ev.proven and ev.examples == 4 and ev.confirmed and ev.delivered == 1


async def test_conflicting_examples_are_not_proven(ctx):
    for e, n in [("priya.sharma@acme.in", "Priya Sharma"), ("rohit.gupta@acme.in", "Rohit Gupta"), ("anand.kumar@acme.in", "Anand Kumar"),
                 ("meera@acme.in", "Meera Nair"), ("vikram@acme.in", "Vikram Rao")]:
        await _known(ctx.db, e, n)
    ev = await domain_evidence(ctx, "acme.in")
    assert ev.pattern == "{first}.{last}" and ev.agreement == 0.6 and not ev.proven and "disagree" in ev.reason


async def test_bounces_in_the_format_without_deliveries_kill_the_proof(ctx):
    for e, n in [("priya.sharma@acme.in", "Priya Sharma"), ("rohit.gupta@acme.in", "Rohit Gupta"), ("anand.kumar@acme.in", "Anand Kumar")]:
        await _known(ctx.db, e, n)
    await _delivered(ctx.db, "meera.nair@acme.in", "Meera Nair", state="bounced")
    ev = await domain_evidence(ctx, "acme.in")
    assert not ev.proven and "bounced" in ev.reason


# ---------------------------------------------------------------------------------------------------------- levels
async def _person(db, name):
    from enricher.extract.names import parse_name

    n = parse_name(name)
    return {"id": 1, "full_name": name, "first_name": n.first, "last_name": n.last}


async def test_levels_without_smtp(ctx):
    for e, n in [("priya.sharma@acme.in", "Priya Sharma"), ("rohit.gupta@acme.in", "Rohit Gupta"), ("anand.kumar@acme.in", "Anand Kumar")]:
        await _known(ctx.db, e, n)
    a = await assess(ctx, _contact("meera.nair@acme.in"), await _person(ctx.db, "Meera Nair"))
    assert (a.level, a.state) == ("L3", "ready")
    a = await assess(ctx, _contact("meera@acme.in"), await _person(ctx.db, "Meera Nair"))
    assert (a.level, a.state) == ("L5", "parked")                               # off-format guess
    a = await assess(ctx, _contact("careers@acme.in", origin="published", ctype="published_generic"), None)
    assert (a.level, a.state) == ("L1", "ready")
    await _delivered(ctx.db, "old.contact@acme.in", "Old Contact")
    a = await assess(ctx, _contact("old.contact@acme.in"), await _person(ctx.db, "Old Contact"))
    assert a.level == "L2" and a.state == "ready"
    await _delivered(ctx.db, "gone.person@acme.in", "Gone Person", state="bounced")
    a = await assess(ctx, _contact("gone.person@acme.in"), await _person(ctx.db, "Gone Person"))
    assert a.state == "invalid"
    a = await assess(ctx, _contact("x.y@unknown-co.in"), await _person(ctx.db, "X Yadav"))
    assert (a.level, a.state) == ("L6", "parked")                               # no examples at all
    a = await assess(ctx, _contact("a.b@nomail-co.in"), await _person(ctx.db, "A Bose"))
    assert a.state == "invalid"                                                   # domain takes no mail
    a = await assess(ctx, _contact("someone@gmail.com"), await _person(ctx.db, "Some One"))
    assert a.state == "invalid"                                                   # personal free-mail never used


async def test_sheet_address_off_format_stays_parked(ctx):
    for e, n in [("priya.sharma@acme.in", "Priya Sharma"), ("rohit.gupta@acme.in", "Rohit Gupta"), ("anand.kumar@acme.in", "Anand Kumar")]:
        await _known(ctx.db, e, n)
    a = await assess(ctx, _contact("mnair@acme.in", origin="seed_db"), await _person(ctx.db, "Meera Nair"))
    assert a.state == "parked" and a.level == "L5"


async def test_smtp_upgrades_to_L4_and_catches_invalid(ctx, monkeypatch):
    from aiosmtpd.controller import Controller
    import socket

    class H:
        async def handle_RCPT(self, server, session, envelope, address, rcpt_options):
            if address.lower() == "real.person@acme.in":
                envelope.rcpt_tos.append(address)
                return "250 OK"
            return "550 5.1.1 No such user"

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    ctrl = Controller(H(), hostname="127.0.0.1", port=port)
    ctrl.start()
    try:
        ctx.settings.smtp.mode, ctx.settings.smtp.port = "smtp", port
        ctx.settings.smtp.mail_from, ctx.settings.smtp.helo_name = "me@example.org", "test.local"
        ctx.prober.mail_from, ctx.prober.helo = "me@example.org", "test.local"
        a = await assess(ctx, _contact("real.person@acme.in"), await _person(ctx.db, "Real Person"))
        assert (a.level, a.state, a.verify_result) == ("L4", "ready", "valid")
        a = await assess(ctx, _contact("fake.person@acme.in"), await _person(ctx.db, "Fake Person"))
        assert a.state == "invalid"
    finally:
        ctrl.stop()


async def test_auto_mode_uses_cached_port25_state(ctx):
    ctx.settings.smtp.mode = "auto"
    ctx.prober.mail_from = "me@example.org"
    await ctx.db.set_meta("smtp:port25", "closed")
    await ctx.db.set_meta("smtp:port25_checked_at", now_iso())
    assert await ctx.verifier.smtp_available() is False
    await ctx.db.set_meta("smtp:port25", "open")
    assert await ctx.verifier.smtp_available() is True


# ---------------------------------------------------------------------------------------------------------- sheet
def test_contacts_sheet_reader(tmp_path):
    from enricher.sources.contacts_sheet import read_contacts_sheet

    p = tmp_path / "Company_contacts.csv"
    p.write_text(
        "Company Name ,Name,Position,Email,LinkedIn URL,,Mail Sent?\n"
        "ACT FIBERNET,SUMIT SINDHIWANI,TA,\"itssindhwani85@gmail.com, sumit.sindhwani@actcorp.in\",https://www.linkedin.com/in/x,,\n"
        "ACT FIBERNET,SHILPA NAIR,HRBP,\"nair.shilpa01@gmail.com, shilpa.nair@actcorp.in\",https://www.linkedin.com/in/y,,\n"
        "ACT FIBERNET,NEW PERSON,HR,,,,\n"
        "7-ELEVEN,AKSHAY KUMAR,TA HEAD,\"kumaaksh@qti.qualcomm.com, akshay.kumar@7-11.com\",,,\n"
        "Globex,Only Gmail,HR,someone@gmail.com,,,\n"
        "Acme Labs,Priya Sharma,CTO,priya.sharma@acmelabs.in,,,\n"
        "Acme Labs,Rohit Gupta,HR,rohit.gupta@acmelabs.in,,,\n"
        "Novo Nordisk,Asha Rao,HR,asha.rao@lilly.com,,,\n"
        "Novo Nordisk,Asha Rao,HR,arao@lilly.com,,,\n"
        ",No Company,HR,x@y.in,,,\n", encoding="utf-8")
    comps, rep = read_contacts_sheet(p)
    by = {c.name: c for c in comps}
    act = by["ACT FIBERNET"]
    # 2 people, domain unlike the name -> only a hint (the homepage check must confirm it)
    assert act.domain is None and act.notes["seed_domain"] == "actcorp.in" and act.notes["seed_votes"] == 2 and act.notes["wanted"] is True
    assert by["Acme Labs"].domain == "acmelabs.in"                                      # 2 people + domain matches the name -> trusted
    assert by["Novo Nordisk"].domain is None and by["Novo Nordisk"].notes["seed_domain"] == "lilly.com"   # a previous employer: hint only
    names = {h["full_name"]: h for h in act.people_hints}
    assert set(names) == {"Sumit Sindhiwani", "Shilpa Nair", "New Person"}
    assert names["Sumit Sindhiwani"]["sheet_email"] == "sumit.sindhwani@actcorp.in"     # one-letter typo tolerated
    assert names["New Person"]["sheet_email"] is None and names["New Person"]["source_url"].endswith("#row=4")
    eleven = by["7-ELEVEN"]
    assert eleven.domain is None and eleven.notes["seed_domain"] == "7-11.com"            # 1 vote -> hint only
    assert all("qualcomm" not in k["email"] for k in eleven.known_emails)                  # junk address ignored
    assert by["Globex"].known_emails == [] and "seed_domain" not in by["Globex"].notes    # free-mail is never evidence
    assert rep["companies"] == 5 and rep["free_mail_only"] == 1
    assert all("linkedin" not in str(h) for c in comps for h in c.people_hints)


# ---------------------------------------------------------------------------------------------------------- people rules
def test_rule_based_people_extraction():
    from enricher.extract.people_rules import extract_people

    html = """<html><body>
      <script type="application/ld+json">{"@type":"Organization","founder":[{"@type":"Person","name":"Nithin Kamath","jobTitle":"Founder & CEO"}]}</script>
      <div itemscope itemtype="https://schema.org/Person"><span itemprop="name">Kiran Rao</span><span itemprop="jobTitle">CTO</span></div>
      <div class=card><h3>Priya Sharma</h3><p>Co-founder &amp; CTO</p></div>
      <div class=card><h3>R. Karthik</h3><p>Head of Engineering</p></div>
      <p>Anand Kumar, VP Engineering</p><p>Meera Nair - Talent Acquisition Lead</p>
      <h2>Our Team</h2><p>We are hiring engineers</p><h3>Contact Us</h3><p>Head office, Bengaluru</p>
    </body></html>"""
    got = {p.full_name: p.title for p in extract_people(html)}
    assert got == {"Nithin Kamath": "Founder & CEO", "Kiran Rao": "CTO", "Priya Sharma": "Co-founder & CTO", "R. Karthik": "Head of Engineering",
                   "Anand Kumar": "VP Engineering", "Meera Nair": "Talent Acquisition Lead"}


# ---------------------------------------------------------------------------------------------------------- search
def test_ddg_results_parsing_and_linkedin_dropped(fixtures):
    from enricher.net.denylist import Denylist
    from enricher.search.ddg import is_challenge, parse_results

    html = (fixtures / "ddg_results.html").read_text(encoding="utf-8")
    hits = parse_results(html)
    assert len(hits) == 8 and len({h.url for h in hits}) == 8 and not is_challenge(html)
    kept = [h for h in hits if not Denylist().discard_search_result(h.url)]
    assert kept and all("linkedin" not in h.url and "theorg" not in h.url and "theofficialboard" not in h.url for h in kept)
    assert any("razorpay.com/newsroom" in h.url for h in kept)


async def test_ddg_refuses_linkedin_queries(settings, db):
    from enricher.net.denylist import Denylist
    from enricher.search.ddg import DDGSearch

    s = DDGSearch(settings, fetcher=None, db=db, denylist=Denylist())
    with pytest.raises(ValueError):
        await s.search("site:linkedin.com/in acme cto")


# ---------------------------------------------------------------------------------------------------------- politeness
async def test_host_slots_space_requests_across_processes(settings, db):
    """Two Fetchers (as if in two agent processes) share one host interval through the DB."""
    from enricher.net.fetcher import Fetcher

    settings.fetch.per_host_interval_s = 0.4
    a, b = Fetcher(settings, db), Fetcher(settings, db)
    t0 = time.monotonic()
    stamps = []
    for f in (a, b, a, b):
        async with f.polite("example.in"):
            stamps.append(time.monotonic() - t0)
    gaps = [round(y - x, 2) for x, y in zip(stamps, stamps[1:])]
    assert all(g >= 0.35 for g in gaps), gaps
    await a.aclose()
    await b.aclose()


# ---------------------------------------------------------------------------------------------------------- agents
def test_agent_list_respects_settings(settings):
    from enricher.agents import agent_names

    names = agent_names(settings)
    assert names[0] == "housekeeping" and "source:contacts_sheet" in names and "stage:verify" in names
    settings.jobboards.enabled = ["internshala"]
    assert "source:naukri" not in agent_names(settings)


async def test_source_agent_claims_only_its_own_discover_jobs(queue):
    await queue.enqueue("discover", "source", 2)
    await queue.enqueue("discover", "source", 7)
    j = await queue.claim("discover", "w", entity_id=7)
    assert j and j.entity_id == 7
    assert await queue.claim("discover", "w", entity_id=7) is None
    assert (await queue.claim("discover", "w", entity_id=2)).entity_id == 2


def test_housekeeping_orchestrator_runs_no_stage_workers(settings):
    from enricher.config import STAGES
    from enricher.orchestrator import Orchestrator

    class C:
        pass

    c = C()
    c.settings = settings
    assert Orchestrator(c, stages=[], periodic=True).stages == []
    assert Orchestrator(c).stages == list(STAGES)


@pytest.mark.parametrize("title,company,elsewhere", [
    ("Salesforce CEO", "BIRDEYE", True), ("Cofounder ex CEO,", "BIRDEYE", True), ("Managing Director, SVC", "BIRDEYE", True),
    ("CEO & Co-Founder of Zerodha", "DIGIO", True), ("Partner at Accel", "X", True), ("Board Member", "X", True),
    ("Co-Founder & CEO, GoKwik", "GOKWIK", False), ("GoKwik CTO", "GOKWIK", False), ("Head of Engineering", "X", False),
    ("VP, Engineering", "BIRDEYE", False), ("EVP, Chief Product Officer", "HERE TECHNOLOGIES", False),
    ("Engineering Team Lead – Firmware", "FOURTH FRONTIER", False), ("Asst. HR Manager", "FOURTH FRONTIER", False),
    ("Head of Talent Acquisition", "X", False), ("CTO at Innovaccer", "INNOVACCER", False),
    (", Chief People Officer, Crunchbase", "ZAPIER", True), (", Solutions Architect, Prisma Browser, Palo Alto Networks", "ZAPIER", True),
    ("Chief People Officer", "ZAPIER", False), ("Group Engineering Manager, QuickBooks Team", "INTUIT", False),
    ("Executive Vice President, Chief People & Places Officer", "INTUIT", False), ("CTO, Coinbase", "KHATABOOK", True),
    ("Co-Founder and Chief Growth Officer, Mcaffeine", "GOKWIK", True), ("VP of Product, Mastery Coding", "MAGIC EDTECH", True), ("Co-founder & CTO", "locobuzz", False), ("Group Chief Human Resources Officer", "ANGEL ONE", False),
])
def test_titles_at_other_organisations_are_rejected(title, company, elsewhere):
    from enricher.extract.names import title_elsewhere

    assert title_elsewhere(title, company) is elsewhere


def test_role_words_are_not_person_names():
    from enricher.extract.names import plausible_person_name

    assert not plausible_person_name("Backend Developer") and not plausible_person_name("Digital Health Executive")
    assert plausible_person_name("Marc Benioff") and plausible_person_name("Dr. YiDing Yu") and plausible_person_name("Chhotu Kumar")
    assert not plausible_person_name("Galytix CEO", "GALYTIX") and not plausible_person_name("Galytix CEO")
    assert plausible_person_name("Wade Foster", "ZAPIER")
