"""Everything a stage needs, built once per process."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from .budget import Budget
from .config import Profile, Settings, load_profile, load_settings
from .db import Database
from .llm.client import LLM
from .net.denylist import Denylist
from .net.fetcher import Fetcher
from .net.render import Renderer
from .queue import Queue
from .search.base import NullSearch, SearchProvider
from .verify.engine import VerifyEngine
from .verify.hunter import Hunter
from .verify.smtp_probe import SmtpProber

log = logging.getLogger("enricher.context")


@dataclass
class Context:
    settings: Settings
    profile: Profile
    db: Database
    queue: Queue
    budget: Budget
    denylist: Denylist
    fetcher: Fetcher
    renderer: Renderer
    llm: LLM
    search: SearchProvider
    prober: SmtpProber
    verifier: VerifyEngine
    hunter: Hunter
    skills: dict[str, Any] | None = None
    stats: dict[str, int] = field(default_factory=dict)

    def bump(self, key: str, n: int = 1) -> None:
        self.stats[key] = self.stats.get(key, 0) + n

    def reload_profile(self) -> Profile:
        self.profile = load_profile(self.settings)
        return self.profile

    def skills_text(self) -> str:
        """Compact text of the skills profile for prompts."""
        p = self.profile
        parts = [f"Target roles: {', '.join(p.roles)}",
                 f"Employment: {', '.join(p.employment)}; work mode: {', '.join(p.work_mode)}; locations ok: {', '.join(p.locations_ok)}",
                 f"Keywords wanted: {', '.join(p.keywords_include)}", f"Keywords to avoid: {', '.join(p.keywords_exclude)}"]
        if self.skills:
            s = self.skills
            parts.append(f"Skills: {', '.join(s.get('skills', [])[:30])}")
            parts.append(f"Languages: {', '.join(s.get('languages', []))}; frameworks: {', '.join(s.get('frameworks', [])[:20])}")
            parts.append(f"Domains: {', '.join(s.get('domains', []))}; seniority: {s.get('seniority', '')}")
            if s.get("summary"):
                parts.append(f"Summary: {s['summary']}")
        return "\n".join(parts)

    def stack_terms(self) -> set[str]:
        terms = {k.lower() for k in self.profile.keywords_include}
        if self.skills:
            for key in ("skills", "languages", "frameworks"):
                terms |= {str(x).lower() for x in self.skills.get(key, [])}
        return terms

    async def aclose(self) -> None:
        for closer in (self.renderer.aclose, self.fetcher.aclose):
            try:
                await closer()
            except Exception as exc:
                log.debug("close: %s", exc)
        if hasattr(self.search, "aclose"):
            try:
                await self.search.aclose()  # type: ignore[attr-defined]
            except Exception:
                pass
        await self.db.close()


async def build_context(settings: Settings | None = None) -> Context:
    settings = settings or load_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    profile = load_profile(settings)
    db = await Database(settings.db_path).open()
    queue = Queue(db, settings.queue)
    budget = Budget(db, settings)
    denylist = Denylist()
    fetcher = Fetcher(settings, db, denylist)
    renderer = Renderer(fetcher, settings.fetch.render_max_concurrent)
    llm = LLM(settings, db, budget)
    search: SearchProvider = NullSearch()
    import os

    prov = settings.search.provider
    if prov == "brave" and os.getenv("BRAVE_API_KEY", "").strip():
        from .search.brave import BraveSearch

        search = BraveSearch(budget, denylist, db)
    elif prov == "ddg":
        from .search.ddg import DDGSearch

        search = DDGSearch(settings, fetcher, db, denylist)
        if settings.search.brave_fallback and os.getenv("BRAVE_API_KEY", "").strip():
            from .search.base import FallbackSearch
            from .search.brave import BraveSearch

            search = FallbackSearch(search, BraveSearch(budget, denylist, db, daily_max=settings.search.brave_daily_max))
    prober = SmtpProber(settings, db)
    verifier = VerifyEngine(settings, db, prober)
    hunter = Hunter(budget)
    skills = None
    if settings.skills_profile_path.exists():
        try:
            skills = json.loads(settings.skills_profile_path.read_text(encoding="utf-8"))
        except ValueError:
            log.warning("skills_profile.json is not valid JSON; ignoring")
    return Context(settings, profile, db, queue, budget, denylist, fetcher, renderer, llm, search, prober, verifier, hunter, skills)
