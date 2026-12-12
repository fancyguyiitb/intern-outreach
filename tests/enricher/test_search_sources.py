"""Common Crawl page discovery, DuckDuckGo -> Brave fallback, Brave kept inside its free credit."""
from __future__ import annotations

import pytest

from enricher.search.base import FallbackSearch, SearchHit
from enricher.search.commoncrawl import pick_pages


def test_common_crawl_picks_people_pages_best_first():
    urls = [
        "https://razorpay.com/blog/author/captn3m0/", "https://razorpay.com/leadership/", "https://razorpay.com/about/",
        "https://razorpay.com/team?ref=x", "https://razorpay.com/static/logo.png", "https://razorpay.com/payments/",
        "https://razorpay.com/blog/2024/05/some-post/", "https://cdn.other.com/team/", "https://in.razorpay.com/our-team/",
        "https://razorpay.com/about/", "https://razorpay.com/newsroom/press-release-x/", "https://razorpay.com/tag/team/",
        "https://razorpay.com/blog/inventory-management/", "https://www.razorpay.com/about-us/", "https://razorpay.com/payment-management-system/",
    ]
    got = pick_pages(urls, "razorpay.com")
    assert got[0] == "https://razorpay.com/leadership/"
    assert "https://razorpay.com/payments/" not in got and all("logo.png" not in u and "other.com" not in u for u in got)
    assert got.count("https://razorpay.com/about/") == 1 and "https://in.razorpay.com/our-team/" in got
    assert all("/tag/" not in u for u in got)
    assert not any("inventory-management" in u or "payment-management" in u or "press-release-x" in u for u in got)  # slugs, not pages
    assert "https://www.razorpay.com/about-us/" in got
    assert got.index("https://razorpay.com/blog/author/captn3m0/") > got.index("https://razorpay.com/about/")


class FakeProvider:
    def __init__(self, name, hits, avail=True):
        self.name, self.hits, self.avail, self.calls = name, hits, avail, 0

    async def available(self, stage=None):
        return self.avail

    async def search(self, query, *, count=8, stage=""):
        self.calls += 1
        return list(self.hits)


H = [SearchHit("t", "https://acme.in/leadership", "s")]


async def test_fallback_only_when_ddg_is_out_or_empty_and_only_for_people():
    ddg, brave = FakeProvider("ddg", H), FakeProvider("brave", H)
    fs = FallbackSearch(ddg, brave)
    assert await fs.search("q", stage="people") == H and brave.calls == 0          # DDG answered: Brave untouched
    ddg.hits = []
    assert await fs.search("q", stage="people") == H and brave.calls == 1          # DDG empty: Brave once
    assert await fs.search("q", stage="resolve_domain") == [] and brave.calls == 1 # resolve never uses Brave
    ddg.avail = False
    assert await fs.available("people") and not await fs.available("resolve_domain")
    brave.avail = False
    assert not await fs.available("people") and await fs.search("q", stage="people") == []


async def test_brave_stays_inside_free_credit_and_daily_max(budget, db, settings):
    from enricher.net.denylist import Denylist
    from enricher.search.brave import BraveSearch

    settings.budgets.brave_monthly_queries = 900
    b = BraveSearch(budget, Denylist(), db, api_key="test-key", daily_max=3)
    assert await b.available("people")
    for _ in range(3):
        await budget.record("brave", 1, 0.0, "people")
    assert not await b.available("people")              # daily max reached
    assert await b.search("acme head of engineering", stage="people") == []   # refused without a request
    with pytest.raises(ValueError):
        await b.search("site:linkedin.com acme cto", stage="people")
    await b.aclose()


def test_brave_monthly_cap_is_under_the_free_credit(settings):
    # $5 free credit at $5 per 1,000 requests (Brave plans page, checked 2026-12-12)
    assert settings.budgets.brave_monthly_queries <= 1000 and settings.search.brave_daily_max <= 50
