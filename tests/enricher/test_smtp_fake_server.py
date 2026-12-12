"""The real prober against a local aiosmtpd server: catch-all never ready, caps enforced, one connection per MX."""
from __future__ import annotations

import asyncio

import pytest
from aiosmtpd.controller import Controller

from enricher.verify import engine as engine_mod
from enricher.verify.engine import VerifyEngine
from enricher.verify.mx import MXResult
from enricher.verify.smtp_probe import RateLimited, SmtpProber


class Handler:
    """Accepts only the addresses in `valid`; `catch_all` accepts everything; counts concurrent sessions."""

    def __init__(self, valid: set[str], catch_all: bool = False):
        self.valid = valid
        self.catch_all = catch_all
        self.active = 0
        self.max_active = 0
        self.rcpts: list[str] = []

    async def handle_RCPT(self, server, session, envelope, address, rcpt_options):
        self.rcpts.append(address.lower())
        if self.catch_all or address.lower() in self.valid:
            envelope.rcpt_tos.append(address)
            return "250 OK"
        return "550 5.1.1 No such user here"

    async def handle_EHLO(self, server, session, envelope, hostname, responses):
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        await asyncio.sleep(0.05)
        self.active -= 1
        session.host_name = hostname
        return responses


def _free_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def smtp_server():
    handler = Handler(valid={"priya@acme-unit.in"})
    ctrl = Controller(handler, hostname="127.0.0.1", port=_free_port())
    ctrl.start()
    yield handler, ctrl
    ctrl.stop()


def _engine(settings, db, ctrl, handler, monkeypatch):
    settings.smtp.port = ctrl.port
    settings.smtp.mode = "smtp"
    settings.smtp.mail_from = "me@example.test"
    settings.smtp.helo_name = "test.local"

    async def fake_mx(domain, timeout=6.0):
        return MXResult(domain, hosts=["127.0.0.1"])

    monkeypatch.setattr(engine_mod, "lookup_mx", fake_mx)
    prober = SmtpProber(settings, db)
    return VerifyEngine(settings, db, prober), prober


async def test_valid_invalid_and_catchall_flow(settings, db, smtp_server, monkeypatch):
    handler, ctrl = smtp_server
    eng, _ = _engine(settings, db, ctrl, handler, monkeypatch)
    v = await eng.verify_address("priya@acme-unit.in", origin="pattern_guess")
    assert v.result == "valid" and v.state == "ready"
    v2 = await eng.verify_address("nobody@acme-unit.in", origin="pattern_guess")
    assert v2.result == "invalid" and v2.state == "invalid"
    # the random catch-all probe ran exactly once for the domain and was rejected
    assert sum(1 for r in handler.rcpts if r.startswith("zz-")) == 1
    row = await db.fetchone("SELECT is_catch_all FROM email_patterns WHERE domain='acme-unit.in'")
    assert row["is_catch_all"] == 0


async def test_catch_all_domain_never_ready(settings, db, smtp_server, monkeypatch):
    handler, ctrl = smtp_server
    handler.catch_all = True
    eng, _ = _engine(settings, db, ctrl, handler, monkeypatch)
    v = await eng.verify_address("anyone@catchall-unit.in", origin="pattern_guess")
    assert v.result == "catch_all" and v.state == "parked"
    # a published address at a catch-all domain is still usable (we did not invent it)
    v2 = await eng.verify_address("hr@catchall-unit.in", origin="published")
    assert v2.state == "ready" and v2.result == "catch_all"
    assert settings.scoring.allow_catchall_with_strong_pattern is False


async def test_per_domain_hourly_cap(settings, db, smtp_server, monkeypatch):
    handler, ctrl = smtp_server
    settings.smtp.max_probes_per_domain_per_hour = 2
    eng, prober = _engine(settings, db, ctrl, handler, monkeypatch)
    await eng.verify_address("priya@acme-unit.in", origin="pattern_guess")  # catch-all probe + 1 = 2 probes
    with pytest.raises(RateLimited):
        await prober.probe("x@acme-unit.in", "127.0.0.1", provider="other", domain="acme-unit.in")


async def test_global_hourly_cap(settings, db, smtp_server, monkeypatch):
    handler, ctrl = smtp_server
    settings.smtp.max_probes_per_hour = 1
    eng, prober = _engine(settings, db, ctrl, handler, monkeypatch)
    await prober.probe("a@one-unit.in", "127.0.0.1", provider="other", domain="one-unit.in")
    with pytest.raises(RateLimited):
        await prober.probe("b@two-unit.in", "127.0.0.1", provider="other", domain="two-unit.in")


async def test_one_connection_per_mx_at_a_time(settings, db, smtp_server, monkeypatch):
    handler, ctrl = smtp_server
    settings.smtp.max_probes_per_domain_per_hour = 50
    settings.smtp.max_probes_per_hour = 500
    eng, prober = _engine(settings, db, ctrl, handler, monkeypatch)
    await asyncio.gather(*(prober.probe(f"u{i}@acme-unit.in", "127.0.0.1", provider="other", domain="acme-unit.in") for i in range(6)))
    assert handler.max_active == 1
    assert len(handler.rcpts) == 6


async def test_refuses_to_probe_without_real_sender(settings, db, smtp_server, monkeypatch):
    handler, ctrl = smtp_server
    eng, prober = _engine(settings, db, ctrl, handler, monkeypatch)
    prober.mail_from = ""
    with pytest.raises(RuntimeError):
        await prober.probe("x@acme-unit.in", "127.0.0.1", provider="other", domain="acme-unit.in")


async def test_no_smtp_mode_parks_guesses(settings, db, smtp_server, monkeypatch):
    handler, ctrl = smtp_server
    eng, _ = _engine(settings, db, ctrl, handler, monkeypatch)
    settings.smtp.mode = "no_smtp"
    v = await eng.verify_address("priya@acme-unit.in", origin="pattern_guess")
    assert v.state == "parked" and v.result == "unknown"
    v2 = await eng.verify_address("careers@acme-unit.in", origin="published")
    assert v2.state == "ready"
    assert handler.rcpts == []  # nothing was probed
