"""Applier settings, read from the repo-root .env."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    return default if v is None else v.strip().lower() in {"1", "true", "yes", "y"}


def _path(name: str, default: str) -> Path:
    p = Path(os.getenv(name, default))
    return p if p.is_absolute() else ROOT / p


OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-5-mini").strip()
OPENAI_FALLBACK_MODELS = ["gpt-5-mini", "gpt-4.1-mini", "gpt-4o-mini"]

RESUME = _path("RESUME_ATTACHMENT_PATH", "resume.pdf")
DB_PATH = _path("DB_PATH", "data/radar.db")
PROFILE = ROOT / "data" / "profile.json"
BROWSER_PROFILE = ROOT / "data" / "browser-profile"
ARTIFACTS = ROOT / "data" / "applications"   # screenshots + generated cover letters

AUTO_SUBMIT = _bool("APPLY_AUTO_SUBMIT", False)
SLOW_MO_MS = int(os.getenv("APPLY_SLOW_MO_MS", "60"))
# watch mode (apply --watch): pace and volume
DAILY_CAP = int(os.getenv("APPLY_DAILY_CAP", "40"))        # submissions per day, then it waits for tomorrow
GAP_SEC = int(os.getenv("APPLY_GAP_SEC", "45"))            # pause between submissions
WATCH_MIN = int(os.getenv("APPLY_WATCH_MIN", "20"))        # how often to look for new postings
SUPPORTED_ATS = ("ashbyhq.com", "greenhouse.io", "lever.co", "workable.com")
