import httpx
import pytest

from enricher.net.denylist import DeniedURL, Denylist, registrable_domain
from enricher.net.robots import Robots


def test_linkedin_never_fetched():
    d = Denylist()
    for u in ("https://www.linkedin.com/in/x", "https://linkedin.com/company/acme", "https://in.linkedin.com/pub/dir/?x=1", "https://lnkd.in/abc"):
        with pytest.raises(DeniedURL):
            d.check(u)
        assert d.discard_search_result(u)


def test_other_denied_hosts():
    d = Denylist()
    for u in ("https://wellfound.com/company/x", "https://www.glassdoor.co.in/x", "https://github.com/org", "https://apollo.io/x"):
        assert not d.allowed(u)


def test_restricted_job_boards_listing_only():
    d = Denylist()
    assert d.allowed("https://internshala.com/internships/python-django-internship/")
    assert d.allowed("https://internshala.com/internships/python-django-internship/page-2/")
    assert d.allowed("https://internshala.com/jobs/backend-development-jobs/")
    assert not d.allowed("https://internshala.com/internship/details/abc123")
    assert not d.allowed("https://internshala.com/internships/python-django-internship/?page=2")
    assert not d.allowed("https://internshala.com/api/x")
    assert not d.allowed("https://internshala.com/student/dashboard")
    assert d.allowed("https://www.naukri.com/python-developer-jobs")
    assert not d.allowed("https://www.naukri.com/python-developer-jobs?pageNo=2")
    assert not d.allowed("https://www.naukri.com/jobapi/v3/search")
    assert not d.allowed("https://www.naukri.com/job-listings-foo-123")


def test_registrable_domain():
    assert registrable_domain("https://jobs.lever.co/acme") == "lever.co"
    assert registrable_domain("Boards.Greenhouse.IO") == "greenhouse.io"
    assert registrable_domain("acme.co.in") == "acme.co.in"
    assert registrable_domain("www.acme.in") == "acme.in"


def _robots(fixtures, name, host):
    r = Robots(httpx.AsyncClient(), "ContactEnricher/0.1 (+mailto:x@y.z)", 24)
    r.preload(host, (fixtures / "robots" / name).read_text(encoding="utf-8"))
    return r


async def test_internshala_robots_fixture(fixtures):
    r = _robots(fixtures, "internshala.txt", "internshala.com")
    assert await r.allowed("https://internshala.com/internships/python-django-internship/")
    assert not await r.allowed("https://internshala.com/internship/details/x")
    assert not await r.allowed("https://internshala.com/job/details/x")
    assert not await r.allowed("https://internshala.com/internships/python?x=1")
    assert not await r.allowed("https://internshala.com/api/jobs")


async def test_naukri_robots_fixture(fixtures):
    r = _robots(fixtures, "naukri.txt", "www.naukri.com")
    assert await r.allowed("https://www.naukri.com/python-developer-jobs")
    assert not await r.allowed("https://www.naukri.com/alljobs/job/x")
    assert not await r.allowed("https://www.naukri.com/recruiters/open-jobs-foo")


async def test_robots_disallow_and_crawl_delay():
    r = Robots(httpx.AsyncClient(), "ContactEnricher/0.1", 24)
    r.preload("example.in", "User-agent: *\nDisallow: /private/\nCrawl-delay: 7\n")
    assert await r.allowed("https://example.in/team")
    assert not await r.allowed("https://example.in/private/x")
    assert await r.crawl_delay("https://example.in/team") == 7.0


def test_parser_handles_blank_line_after_user_agent_and_wildcards():
    from enricher.net.robots import parse_robots

    rules = parse_robots("User-Agent: *\n\nDisallow: /*?*\nDisallow: /private/\nAllow: /private/open\n\nUser-agent: GPTBot\nDisallow: /\n")
    assert rules.allowed("contactenricher", "/team")
    assert not rules.allowed("contactenricher", "/private/x")
    assert rules.allowed("contactenricher", "/private/open/page")      # longer Allow wins
    assert not rules.allowed("contactenricher", "/jobs/x?page=2")       # wildcard
    assert not rules.allowed("gptbot", "/team")                          # specific group
    assert parse_robots("User-agent: *\nDisallow:\n").allowed("x", "/anything")
    assert parse_robots("User-agent: *\nDisallow: /*.pdf$\n").allowed("x", "/a.pdfx") is True
    assert parse_robots("User-agent: *\nDisallow: /*.pdf$\n").allowed("x", "/a.pdf") is False
