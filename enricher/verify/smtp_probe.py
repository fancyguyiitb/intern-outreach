"""The mailbox probe: EHLO -> MAIL FROM -> RCPT TO -> QUIT. No DATA, nothing is ever sent.

Politeness is enforced here, not in callers: one connection per MX host at a time, hourly caps per
domain and overall (counted from the durable smtp_log), a pause per provider after a streak of
`blocked` answers, an honest HELO name and a real MAIL FROM, and no retries around refusals."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import timedelta

import aiosmtplib

from ..config import Settings
from ..db import Database, now_iso, utcnow
from .classify_reply import classify

log = logging.getLogger("enricher.smtp")


class RateLimited(Exception):
    """Hourly cap reached: try again later (not an error about the address)."""


@dataclass
class ProbeResult:
    result: str          # valid | invalid | blocked | unknown
    code: int | None
    detail: str
    mx_host: str


class SmtpProber:
    def __init__(self, settings: Settings, db: Database):
        self.settings = settings
        self.db = db
        self._mx_locks: dict[str, asyncio.Lock] = {}
        self._blocked_streak: dict[str, int] = {}
        self._provider_pause_until: dict[str, object] = {}
        self.helo = settings.smtp.resolved_helo()
        self.mail_from = settings.smtp.resolved_mail_from()

    # -- limits ------------------------------------------------------------------------------
    async def _hourly_counts(self, domain: str) -> tuple[int, int]:
        cutoff = (utcnow() - timedelta(hours=1)).isoformat(timespec="seconds")
        total = await self.db.scalar("SELECT COUNT(*) FROM smtp_log WHERE ts>=?", (cutoff,), 0)
        dom = await self.db.scalar("SELECT COUNT(*) FROM smtp_log WHERE ts>=? AND domain=?", (cutoff, domain), 0)
        return int(total), int(dom)

    def provider_paused(self, provider: str) -> bool:
        until = self._provider_pause_until.get(provider)
        return bool(until and utcnow() < until)

    async def check_limits(self, domain: str, provider: str) -> None:
        if not self.mail_from:
            raise RuntimeError("smtp.mail_from is empty and GMAIL_ADDRESS is not set: refusing to probe without a real sender")
        if self.provider_paused(provider):
            raise RateLimited(f"provider {provider} paused until {self._provider_pause_until[provider]}")
        total, dom = await self._hourly_counts(domain)
        if total >= self.settings.smtp.max_probes_per_hour:
            raise RateLimited(f"global cap {self.settings.smtp.max_probes_per_hour}/h reached")
        if dom >= self.settings.smtp.max_probes_per_domain_per_hour:
            raise RateLimited(f"domain cap {self.settings.smtp.max_probes_per_domain_per_hour}/h reached for {domain}")

    def _note_result(self, provider: str, result: str) -> None:
        if result == "blocked":
            n = self._blocked_streak.get(provider, 0) + 1
            self._blocked_streak[provider] = n
            if n >= self.settings.smtp.provider_block_streak:
                until = utcnow() + timedelta(hours=self.settings.smtp.provider_block_pause_hours)
                self._provider_pause_until[provider] = until
                log.warning("provider %s returned 'blocked' %d times in a row: pausing probes until %s", provider, n, until)
        else:
            self._blocked_streak[provider] = 0

    # -- the probe ---------------------------------------------------------------------------
    async def probe(self, address: str, mx_host: str, *, provider: str = "other", domain: str | None = None) -> ProbeResult:
        domain = domain or address.rsplit("@", 1)[-1].lower()
        await self.check_limits(domain, provider)
        lock = self._mx_locks.setdefault(mx_host, asyncio.Lock())
        async with lock:
            # re-check inside the lock so parallel workers cannot overshoot the cap
            await self.check_limits(domain, provider)
            code, msg = await self._rcpt(address, mx_host)
        result = classify(code, msg)
        detail = f"{code or '-'} {msg}".strip()[:300]
        await self.db.execute(
            "INSERT INTO smtp_log(domain,mx_host,provider,address,code,result,detail,ts) VALUES(?,?,?,?,?,?,?,?)",
            (domain, mx_host, provider, address, code, result, detail, now_iso()),
        )
        self._note_result(provider, result)
        log.info("probe %s via %s -> %s (%s)", address, mx_host, result, detail[:80])
        return ProbeResult(result, code, detail, mx_host)

    async def _rcpt(self, address: str, mx_host: str) -> tuple[int | None, str]:
        t = self.settings.smtp.timeout_s
        smtp = aiosmtplib.SMTP(hostname=mx_host, port=self.settings.smtp.port, local_hostname=self.helo, timeout=t, use_tls=False, start_tls=False)
        try:
            try:
                await smtp.connect()
            except aiosmtplib.SMTPConnectResponseError as exc:  # banner itself refused us (e.g. 554 blocked)
                return exc.code, f"banner: {exc.message}"
            except (aiosmtplib.SMTPConnectError, aiosmtplib.SMTPConnectTimeoutError, aiosmtplib.SMTPTimeoutError, OSError) as exc:
                return None, f"connect failed: {exc}"
            try:
                await smtp.ehlo()
            except aiosmtplib.SMTPHeloError:
                try:
                    await smtp.helo()
                except aiosmtplib.SMTPHeloError as exc:
                    return exc.code, f"helo: {exc.message}"
            try:
                await smtp.mail(self.mail_from)
            except aiosmtplib.SMTPSenderRefused as exc:
                return exc.code, f"mail from refused: {exc.message}"
            try:
                resp = await smtp.rcpt(address)
                return resp.code, resp.message
            except aiosmtplib.SMTPRecipientRefused as exc:
                return exc.code, exc.message
        except aiosmtplib.SMTPServerDisconnected as exc:
            return None, f"disconnected: {exc}"
        except aiosmtplib.SMTPResponseException as exc:
            return exc.code, exc.message
        except (aiosmtplib.SMTPException, asyncio.TimeoutError, OSError) as exc:
            return None, f"{type(exc).__name__}: {exc}"
        finally:
            try:
                if smtp.is_connected:
                    await smtp.quit()
            except Exception:
                try:
                    smtp.close()
                except Exception:
                    pass

    async def banner(self, mx_host: str, timeout: float = 10.0) -> tuple[bool, str]:
        """Preflight: can we reach port 25 at all? Connects, reads the greeting, QUITs."""
        smtp = aiosmtplib.SMTP(hostname=mx_host, port=self.settings.smtp.port, local_hostname=self.helo, timeout=timeout, use_tls=False, start_tls=False)
        try:
            resp = await smtp.connect()
            msg = f"{resp.code} {resp.message}" if resp else "connected"
            try:
                await smtp.quit()
            except Exception:
                pass
            return True, msg
        except aiosmtplib.SMTPConnectResponseError as exc:
            return True, f"{exc.code} {exc.message} (reachable, but refused)"
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"
