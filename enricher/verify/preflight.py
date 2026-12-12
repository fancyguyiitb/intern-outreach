"""Phase 0: is port 25 usable from this network, and does the verifier agree with known-real and
known-fake addresses? Writes smtp.mode to settings.local.yaml and a summary (counts only) to
docs/enricher/decisions.md."""
from __future__ import annotations

import csv
import logging
from dataclasses import dataclass, field
from pathlib import Path

from ..config import ROOT, Settings, write_local_setting
from ..db import Database, now_iso
from .engine import VerifyEngine
from .mx import lookup_mx
from .smtp_probe import RateLimited, SmtpProber

log = logging.getLogger("enricher.preflight")

PROVIDER_DOMAINS = {"google": "gmail.com", "microsoft": "microsoft.com", "zoho": "zoho.com"}


@dataclass
class PreflightReport:
    port25: dict[str, tuple[bool, str]] = field(default_factory=dict)
    calibration: list[dict] = field(default_factory=list)
    mode: str = "no_smtp"
    notes: list[str] = field(default_factory=list)

    @property
    def port25_open(self) -> bool:
        return any(ok for ok, _ in self.port25.values())

    def summary(self) -> dict:
        real = [c for c in self.calibration if c["expected"] == "valid"]
        fake = [c for c in self.calibration if c["expected"] == "invalid"]
        real_nc = [c for c in real if not c.get("catch_all")]
        return {
            "real_total": len(real),
            "real_non_catchall": len(real_nc),
            "real_valid": sum(1 for c in real_nc if c["result"] == "valid"),
            "real_catchall": sum(1 for c in real if c.get("catch_all")),
            "fake_total": len(fake),
            "fake_marked_valid": sum(1 for c in fake if c["result"] == "valid"),
            "by_result": _count(self.calibration, "result"),
            "by_provider": _count(self.calibration, "provider"),
        }


def _count(rows: list[dict], key: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in rows:
        out[str(r.get(key))] = out.get(str(r.get(key)), 0) + 1
    return out


def load_calibration(path: Path) -> list[tuple[str, str]]:
    """CSV with header email,expected (valid|invalid). Lines starting with # are ignored."""
    rows: list[tuple[str, str]] = []
    if not path.exists():
        return rows
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(l for l in fh if not l.startswith("#")):
            e = (row.get("email") or "").strip().lower()
            x = (row.get("expected") or "").strip().lower()
            if e and x in ("valid", "invalid"):
                rows.append((e, x))
    return rows


async def run_preflight(settings: Settings, db: Database, calibration_path: Path | None = None) -> PreflightReport:
    rep = PreflightReport()
    prober = SmtpProber(settings, db)
    # 1. port 25 reachability against three providers' real MX hosts
    for prov, dom in PROVIDER_DOMAINS.items():
        mx = await lookup_mx(dom)
        if not mx.primary:
            rep.port25[prov] = (False, f"could not resolve MX for {dom}: {mx.error}")
            continue
        ok, msg = await prober.banner(mx.primary)
        rep.port25[prov] = (ok, f"{mx.primary}: {msg}")
    if not rep.port25_open:
        rep.mode = "no_smtp"
        rep.notes.append("Port 25 is blocked from this network (usually the ISP / mobile carrier): no SMTP proof here. Contacts are judged by the proof ladder (L1 published, L2 delivered, L3 format proven); `auto` mode starts SMTP checks by itself on a network where port 25 works.")
    else:
        rep.mode = "smtp"

    # 2. calibration
    cal_path = calibration_path or (settings.data_dir / "calibration.csv")
    pairs = load_calibration(cal_path)
    if not pairs:
        rep.notes.append(f"No calibration list at {cal_path} (columns: email,expected). Skipped accuracy check.")
    elif rep.mode == "smtp":
        settings.smtp.mode = "smtp"  # probe with the mode we are testing
        engine = VerifyEngine(settings, db, prober)
        for email, expected in pairs:
            entry = {"email": email, "expected": expected, "result": "skipped", "detail": "", "provider": "", "catch_all": False}
            try:
                mx, info = await engine.domain_info(email.rsplit("@", 1)[-1])
                entry["provider"] = mx.provider if mx else ""
                v = await engine.verify_address(email, origin="pattern_guess")
                entry["result"], entry["detail"] = v.result, v.detail
                entry["catch_all"] = v.result == "catch_all"
            except RateLimited as exc:
                entry["result"], entry["detail"] = "rate_limited", str(exc)
            rep.calibration.append(entry)
        s = rep.summary()
        if s["fake_marked_valid"]:
            rep.notes.append(f"{s['fake_marked_valid']} known-fake address(es) came back valid: verification is NOT trustworthy here.")
            rep.mode = "no_smtp"
        if s["real_non_catchall"] and s["real_valid"] / s["real_non_catchall"] < 0.9:
            rep.notes.append(f"Only {s['real_valid']}/{s['real_non_catchall']} real addresses on non-catch-all domains were confirmed (< 90%).")
    return rep


def persist(settings: Settings, rep: PreflightReport) -> Path:
    # `auto` lets the verify agent start probing by itself whenever this laptop is on a network with port 25
    write_local_setting(settings, "smtp.mode", "auto")
    docs = ROOT / "docs" / "enricher" / "decisions.md"
    docs.parent.mkdir(parents=True, exist_ok=True)
    s = rep.summary()
    lines = [
        f"\n## Preflight {now_iso()}\n",
        f"- Verification mode chosen: **{rep.mode}**",
        "- Port 25: " + "; ".join(f"{p}: {'open' if ok else 'closed'}" for p, (ok, _) in rep.port25.items()),
        f"- Calibration: {s['real_valid']}/{s['real_non_catchall']} real addresses confirmed on non-catch-all domains, "
        f"{s['real_catchall']} real on catch-all domains, {s['fake_marked_valid']}/{s['fake_total']} fakes wrongly marked valid.",
        f"- Results: {s['by_result']}; providers: {s['by_provider']}",
    ]
    lines += [f"- Note: {n}" for n in rep.notes]
    with docs.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return docs
