"""Common rules for job boards (PLAN §5.1): logged-out listing pages only, honest UA, strict budget,
pause for 24 h on a block. Interface shape from arachnode scrapers/base.py (MIT)."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import timedelta

from ...db import now_iso, utcnow
from ...net.fetcher import FetchBlocked

log = logging.getLogger("enricher.jobboards")


@dataclass
class Listing:
    company: str
    title: str
    url: str
    location: str | None = None
    skills: list[str] = field(default_factory=list)
    stipend: str | None = None
    posted_at: str | None = None
    is_internship: bool = False


def role_slug(role: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", role.lower()).strip("-")


class BoardBudget:
    """Per-board daily request budget (counted from the durable fetch_log) and block pause (meta)."""

    def __init__(self, ctx, board: str, host: str):
        self.ctx = ctx
        self.board = board
        self.host = host

    async def requests_today(self) -> int:
        start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")
        return int(await self.ctx.db.scalar(
            "SELECT COUNT(*) FROM fetch_log WHERE host LIKE ? AND ts>=? AND kind!='probe'", (f"%{self.host}", start), 0))

    async def paused_until(self) -> str | None:
        v = await self.ctx.db.get_meta(f"jobboard:{self.board}:paused_until")
        if v and v > now_iso():
            return v
        return None

    async def can_request(self) -> bool:
        if await self.paused_until():
            return False
        return await self.requests_today() < self.ctx.settings.jobboards.max_requests_per_day

    async def pause(self, reason: str) -> None:
        until = (utcnow() + timedelta(hours=self.ctx.settings.jobboards.pause_on_block_hours)).isoformat(timespec="seconds")
        await self.ctx.db.set_meta(f"jobboard:{self.board}:paused_until", until)
        await self.ctx.db.set_meta(f"jobboard:{self.board}:pause_reason", reason[:300])
        log.warning("%s paused until %s: %s", self.board, until, reason)


def is_block(exc: Exception) -> bool:
    return isinstance(exc, FetchBlocked)
