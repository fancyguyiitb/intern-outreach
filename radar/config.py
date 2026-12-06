"""Settings loaded from .env / environment."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


@dataclass
class Settings:
    workers: int = _int("WORKERS", 128)
    hn_months: int = _int("HN_MONTHS", 6)
    yc_batches: int = _int("YC_BATCHES", 10)
    feed_pages: int = _int("FEED_PAGES", 5)
    launch_hn_days: int = _int("LAUNCH_HN_DAYS", 365)
    portfolio_pages_per_round: int = _int("PORTFOLIO_PAGES_PER_ROUND", 150)
    max_open_jobs: int = _int("MAX_OPEN_JOBS", 60)
    parse_processes: int = _int("PARSE_PROCESSES", 0)  # 0 = CPU cores - 2
    crawl_discover_every: int = _int("CRAWL_DISCOVER_EVERY_MIN", 60) * 60
    crawl_export_every: int = _int("CRAWL_EXPORT_EVERY_MIN", 15) * 60
    # remote internships (sources/remote.py)
    remote_home: str = os.getenv("REMOTE_HOME_COUNTRY", "India")
    himalayas_pages: int = _int("HIMALAYAS_PAGES", 10)
    remote_refresh_hours: int = _int("REMOTE_REFRESH_HOURS", 6)
    regions: set[str] = field(
        default_factory=lambda: {r.strip().upper() for r in os.getenv("REGIONS", "US,EU,UK,REMOTE").split(",") if r.strip()}
    )
    max_team_size: int = _int("MAX_TEAM_SIZE", 250)
    max_funding_usd: int = _int("MAX_FUNDING_USD", 150_000_000)
    lookback_days: int = _int("LOOKBACK_DAYS", 120)
    github_token: str | None = os.getenv("GITHUB_TOKEN") or None
    sec_user_agent: str | None = os.getenv("SEC_USER_AGENT") or None
    db_path: Path = ROOT / os.getenv("DB_PATH", "data/radar.db")
    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0 Safari/537.36 startup-radar/0.1"
    )
    per_domain_delay: float = 1.0
    max_pages_per_site: int = 7
    request_timeout: float = 15.0


settings = Settings()
