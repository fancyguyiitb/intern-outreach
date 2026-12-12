"""One place that turns a candidate address into a verdict, following PLAN §8 step by step.

verify_address(...) -> Verdict(result, detail, state) where state is the contacts.state to write."""
from __future__ import annotations

import logging
from dataclasses import dataclass

from ..config import Settings
from ..db import Database, dumps, loads, now_iso
from ..extract.emails import is_free_mail
from .catchall import check_catchall
from .disposable import is_disposable
from .mx import MXResult, lookup_mx
from .smtp_probe import RateLimited, SmtpProber
from .syntax import check_syntax

log = logging.getLogger("enricher.verify")


@dataclass
class Verdict:
    result: str      # valid | invalid | catch_all | unknown | blocked
    detail: str
    state: str       # ready | parked | invalid

    @property
    def is_final_invalid(self) -> bool:
        return self.result == "invalid"


def state_for(result: str, *, origin: str, mx_ok: bool) -> str:
    """The state rules of PLAN §8. Only `valid`, or a published address with MX and no `invalid`, is ready."""
    if result == "valid":
        return "ready"
    if result == "invalid":
        return "invalid"
    if origin == "published" and mx_ok and result in ("unknown", "catch_all", "blocked"):
        return "ready"
    return "parked"


class VerifyEngine:
    def __init__(self, settings: Settings, db: Database, prober: SmtpProber):
        self.settings = settings
        self.db = db
        self.prober = prober
        import asyncio

        self._avail_lock = asyncio.Lock()

    async def smtp_available(self) -> bool:
        """mode smtp -> yes; no_smtp -> no; auto -> port 25 reachable right now (checked every recheck_hours,
        result shared through the meta table so the dashboard and other agents see it)."""
        mode = self.settings.smtp.mode
        if mode == "smtp":
            return True
        if mode != "auto":
            return False
        if not self.prober.mail_from:
            return False
        async with self._avail_lock:
            state = await self.db.get_meta("smtp:port25")
            checked = await self.db.get_meta("smtp:port25_checked_at")
            from ..net.fetcher import days_ago

            age_h = (days_ago(checked) or 1e9) * 24 if checked else 1e9
            if state and age_h < self.settings.smtp.recheck_hours:
                return state == "open"
            ok = False
            for dom in ("gmail.com", "outlook.com"):
                mx = await lookup_mx(dom)
                if mx.primary:
                    reachable, _ = await self.prober.banner(mx.primary, timeout=8)
                    if reachable:
                        ok = True
                        break
            prev = state
            await self.db.set_meta("smtp:port25", "open" if ok else "closed")
            await self.db.set_meta("smtp:port25_checked_at", now_iso())
            if prev and prev != ("open" if ok else "closed"):
                await self.db.set_meta("smtp:port25_changed_at", now_iso())
                log.warning("port 25 is now %s", "OPEN: SMTP verification active" if ok else "closed: proof ladder only")
            return ok

    async def domain_info(self, domain: str, *, refresh_hours: int = 24 * 7) -> tuple[MXResult | None, dict]:
        """MX + provider + catch-all status for a domain, cached in email_patterns."""
        row = await self.db.fetchone("SELECT * FROM email_patterns WHERE domain=?", (domain,))
        info = dict(row) if row else {}
        from ..net.fetcher import days_ago

        age = days_ago(info.get("mx_checked_at")) if info else None
        mx: MXResult | None = None
        if not info.get("mx_checked_at") or age is None or age > refresh_hours / 24:
            mx = await lookup_mx(domain)
            ts = now_iso()
            await self.db.execute(
                "INSERT INTO email_patterns(domain,mx_host,mx_provider,mx_checked_at,created_at,updated_at) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(domain) DO UPDATE SET mx_host=excluded.mx_host, mx_provider=excluded.mx_provider, "
                "mx_checked_at=excluded.mx_checked_at, updated_at=excluded.updated_at",
                (domain, mx.primary or ("" if mx.status == "none" else "a_only"), mx.provider, ts, ts, ts),
            )
            row = await self.db.fetchone("SELECT * FROM email_patterns WHERE domain=?", (domain,))
            info = dict(row) if row else {}
            info["_mx"] = mx
        else:
            host = info.get("mx_host") or ""
            mx = MXResult(domain, hosts=[host] if host and host != "a_only" else [], has_a=(host == "a_only"))
            info["_mx"] = mx
        return mx, info

    async def ensure_catchall(self, domain: str, info: dict, mx: MXResult) -> bool | None:
        if info.get("catchall_checked_at") and info.get("is_catch_all") is not None:
            from ..net.fetcher import days_ago

            if (days_ago(info["catchall_checked_at"]) or 0) < self.settings.scoring.reverify_days:
                return bool(info["is_catch_all"])
        if not mx.primary:
            return None
        is_ca, probe = await check_catchall(self.prober, domain, mx.primary, mx.provider)
        if is_ca is not None:
            await self.db.execute(
                "UPDATE email_patterns SET is_catch_all=?, catchall_checked_at=?, updated_at=? WHERE domain=?",
                (1 if is_ca else 0, now_iso(), now_iso(), domain),
            )
        return is_ca

    async def verify_address(self, email: str, *, origin: str) -> Verdict:
        """Full §8 flow for one address. Raises RateLimited when the hourly caps are hit (retry later)."""
        ok, norm, reason = check_syntax(email)
        if not ok:
            return Verdict("invalid", f"syntax: {reason}", "invalid")
        domain = norm.rsplit("@", 1)[-1]
        if is_disposable(domain):
            return Verdict("invalid", "disposable domain", "invalid")
        if is_free_mail(domain) and origin != "published":
            return Verdict("invalid", "free-mail domain guesses are never made", "invalid")

        mx, info = await self.domain_info(domain)
        assert mx is not None
        if mx.status == "none":
            return Verdict("invalid", f"no MX / no A record ({mx.error or 'domain accepts no mail'})", "invalid")
        if mx.status == "a_only":
            return Verdict("unknown", "no MX record (A-record fallback only)", state_for("unknown", origin=origin, mx_ok=True))
        if not info.get("verifier_reliable", 1):
            return Verdict("unknown", "domain marked unreliable after bounces", "parked")

        if not await self.smtp_available():
            return Verdict("unknown", "no_smtp: port 25 not usable from this network",
                           state_for("unknown", origin=origin, mx_ok=True))

        is_ca = await self.ensure_catchall(domain, info, mx)
        if is_ca is True:
            # a published address at a catch-all domain is still fine to use; a guess is not
            return Verdict("catch_all", "domain accepts every address (catch-all)", state_for("catch_all", origin=origin, mx_ok=True))

        probe = await self.prober.probe(norm, mx.primary, provider=mx.provider, domain=domain)
        result = probe.result
        if result == "unknown" and probe.code and 400 <= probe.code < 500:
            # greylisting: one retry after the configured wait, then it stays unknown
            import asyncio

            await asyncio.sleep(0)  # the caller decides whether to wait; see stage s7
            return Verdict("unknown", f"greylisted: {probe.detail}", state_for("unknown", origin=origin, mx_ok=True))
        if result == "valid" and is_ca is None:
            # the catch-all test did not conclude; a 250 then proves nothing for a guess
            if origin != "published":
                return Verdict("unknown", f"250 but catch-all status unknown: {probe.detail}", "parked")
        return Verdict(result, probe.detail, state_for(result, origin=origin, mx_ok=True))


__all__ = ["VerifyEngine", "Verdict", "RateLimited", "state_for"]
