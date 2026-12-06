"""GitHub org public members -> names, public emails, blogs. Only data users chose to make public."""
from __future__ import annotations

import logging

from ..config import settings
from ..http import Fetcher

log = logging.getLogger("radar.github")
API = "https://api.github.com"


class GitHub:
    def __init__(self, f: Fetcher):
        self.f = f
        self.remaining = 60 if not settings.github_token else 5000
        self.headers = {"Accept": "application/vnd.github+json", "User-Agent": "startup-radar/0.1"}
        if settings.github_token:
            self.headers["Authorization"] = f"Bearer {settings.github_token}"

    async def _get(self, path: str):
        if self.remaining <= 3:
            return None
        r = await self.f.get(API + path, headers=self.headers, polite=False, robots=False)
        if r is None:
            return None
        try:
            self.remaining = int(r.headers.get("x-ratelimit-remaining", self.remaining))
        except ValueError:
            pass
        if r.status_code != 200:
            return None
        try:
            return r.json()
        except Exception:
            return None

    async def org_people(self, org: str, max_members: int = 25) -> list[dict]:
        members = await self._get(f"/orgs/{org}/public_members?per_page={max_members}")
        if members is None:
            u = await self._get(f"/users/{org}")
            if not u:
                return []
            if u.get("type") == "User":
                p = self._person(u)
                return [p] if p else []
            return []
        out = []
        for m in members[:max_members]:
            u = await self._get(f"/users/{m['login']}")
            if u:
                out.append(self._person(u))
        return [p for p in out if p]

    @staticmethod
    def _person(u: dict) -> dict | None:
        name = (u.get("name") or "").strip()
        if not name or len(name.split()) < 2:
            return None
        return {
            "name": name,
            "github": u.get("login"),
            "email": u.get("email"),
            "title": (u.get("bio") or "")[:80] or None,
            "twitter": f"https://x.com/{u['twitter_username']}" if u.get("twitter_username") else None,
            "source": "github",
            "source_url": u.get("html_url"),
            "location": u.get("location"),
        }
