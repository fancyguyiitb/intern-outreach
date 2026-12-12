"""Source adapters. Each yields DiscoveredCompany items; s1_discover upserts them."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

SOURCE_IDS = {"seed_csv": 1, "internshala": 2, "naukri": 3, "funding_news": 4, "yc": 5, "hn_hiring": 6, "contacts_sheet": 7}
INDIA_ONLY_SOURCES = {"funding_news", "internshala", "naukri"}


@dataclass
class DiscoveredCompany:
    name: str
    source: str
    source_url: str
    website: str | None = None
    domain: str | None = None               # set only when certain (e.g. from a known work email)
    people_hints: list[dict[str, Any]] = field(default_factory=list)   # {full_name, title, source_url}
    known_emails: list[dict[str, Any]] = field(default_factory=list)   # {email, full_name, source_url, kind}
    opening: dict[str, Any] | None = None    # {title, location, url, skills, stipend, posted_at, is_internship, source}
    notes: dict[str, Any] = field(default_factory=dict)

    @property
    def india_only(self) -> bool:
        return self.source in INDIA_ONLY_SOURCES
