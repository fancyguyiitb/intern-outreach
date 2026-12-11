"""Optional Hunter.io email verifier for top-priority parked contacts. Only runs with HUNTER_API_KEY.

Endpoint (Hunter docs): GET https://api.hunter.io/v2/email-verifier?email=...&api_key=...
-> {"data": {"status": "valid|invalid|accept_all|webmail|disposable|unknown", "result": "deliverable|undeliverable|risky", ...}}
Not exercised live during development (no key); parsing is defensive and anything unexpected -> unknown."""
from __future__ import annotations

import logging
import os

import httpx

from ..budget import Budget, BudgetExceeded

log = logging.getLogger("enricher.hunter")
URL = "https://api.hunter.io/v2/email-verifier"


class Hunter:
    def __init__(self, budget: Budget, api_key: str | None = None):
        self.key = api_key or os.getenv("HUNTER_API_KEY", "").strip()
        self.budget = budget

    @property
    def configured(self) -> bool:
        return bool(self.key)

    async def verify(self, email: str, stage: str = "verify") -> tuple[str, str]:
        """-> (result, detail) with result in valid|invalid|catch_all|unknown."""
        if not self.key:
            return "unknown", "hunter not configured"
        try:
            await self.budget.check("hunter", 1)
        except BudgetExceeded as exc:
            return "unknown", str(exc)
        try:
            async with httpx.AsyncClient(timeout=30) as c:
                r = await c.get(URL, params={"email": email, "api_key": self.key})
        except httpx.HTTPError as exc:
            return "unknown", f"hunter request failed: {exc}"
        await self.budget.record("hunter", 1, 0.0, stage, email)
        if r.status_code != 200:
            return "unknown", f"hunter HTTP {r.status_code}"
        data = (r.json() or {}).get("data") or {}
        status = str(data.get("status") or "")
        result = str(data.get("result") or "")
        detail = f"hunter status={status} result={result}"
        if status == "valid" and result == "deliverable":
            return "valid", detail
        if status == "invalid" or result == "undeliverable":
            return "invalid", detail
        if status == "accept_all":
            return "catch_all", detail
        return "unknown", detail
