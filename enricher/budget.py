"""Hard monthly caps per paid service, checked BEFORE each call with a conservative estimate.

services:  openai (USD), brave (queries), hunter (credits). A daily soft cap
(monthly / days-in-month * daily_multiplier) stops one night from burning the month."""
from __future__ import annotations

import calendar
import logging
from dataclasses import dataclass

from .config import Settings
from .db import Database, now_iso, utcnow

log = logging.getLogger("enricher.budget")


class BudgetExceeded(Exception):
    def __init__(self, service: str, message: str):
        super().__init__(message)
        self.service = service


@dataclass
class BudgetStatus:
    service: str
    unit: str
    month_used: float
    month_cap: float
    day_used: float
    day_cap: float

    @property
    def month_left(self) -> float:
        return max(0.0, self.month_cap - self.month_used)

    @property
    def blocked(self) -> bool:
        return self.month_used >= self.month_cap or self.day_used >= self.day_cap


class Budget:
    def __init__(self, db: Database, settings: Settings):
        self.db = db
        self.settings = settings

    def _cap(self, service: str) -> tuple[str, float]:
        b = self.settings.budgets
        if service == "openai":
            return "usd", float(b.openai_monthly_usd)
        if service == "brave":
            return "queries", float(b.brave_monthly_queries)
        if service == "hunter":
            return "credits", float(b.hunter_monthly_credits)
        raise ValueError(f"unknown service {service}")

    @staticmethod
    def _month_start() -> str:
        n = utcnow()
        return n.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")

    @staticmethod
    def _day_start() -> str:
        n = utcnow()
        return n.replace(hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")

    async def status(self, service: str) -> BudgetStatus:
        unit, cap = self._cap(service)
        col = "cost_usd" if unit == "usd" else "units"
        month_used = await self.db.scalar(
            f"SELECT COALESCE(SUM({col}),0) FROM ledger WHERE service=? AND ts>=?", (service, self._month_start()), 0.0
        )
        day_used = await self.db.scalar(
            f"SELECT COALESCE(SUM({col}),0) FROM ledger WHERE service=? AND ts>=?", (service, self._day_start()), 0.0
        )
        n = utcnow()
        days = calendar.monthrange(n.year, n.month)[1]
        day_cap = cap / days * self.settings.budgets.daily_multiplier
        return BudgetStatus(service, unit, float(month_used), cap, float(day_used), day_cap)

    async def check(self, service: str, estimate: float) -> None:
        """Raise BudgetExceeded if spending `estimate` (USD or units) would cross a cap."""
        st = await self.status(service)
        if st.month_used + estimate > st.month_cap:
            raise BudgetExceeded(service, f"{service}: monthly cap {st.month_cap:g} {st.unit} would be exceeded "
                                          f"({st.month_used:.4g} used + {estimate:.4g})")
        if st.day_used + estimate > st.day_cap:
            raise BudgetExceeded(service, f"{service}: daily soft cap {st.day_cap:.4g} {st.unit} would be exceeded "
                                          f"({st.day_used:.4g} used + {estimate:.4g})")

    async def record(self, service: str, units: float, cost_usd: float, stage: str | None, detail: str = "") -> None:
        await self.db.execute(
            "INSERT INTO ledger(service,units,cost_usd,stage,detail,ts) VALUES(?,?,?,?,?,?)",
            (service, units, cost_usd, stage, detail[:300], now_iso()),
        )

    async def all_status(self) -> list[BudgetStatus]:
        return [await self.status(s) for s in ("openai", "brave", "hunter")]

    async def spend_by_stage(self, service: str = "openai") -> list[dict]:
        rows = await self.db.fetchall(
            "SELECT stage, COUNT(*) AS calls, SUM(units) AS units, SUM(cost_usd) AS cost FROM ledger "
            "WHERE service=? AND ts>=? GROUP BY stage ORDER BY cost DESC",
            (service, self._month_start()),
        )
        return [dict(r) for r in rows]
