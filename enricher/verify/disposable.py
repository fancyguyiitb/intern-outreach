"""Throwaway-domain blocklist (enricher/data/disposable_domains.txt)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

_PATH = Path(__file__).resolve().parent.parent / "data" / "disposable_domains.txt"


@lru_cache(maxsize=1)
def disposable_domains() -> frozenset[str]:
    out: set[str] = set()
    if _PATH.exists():
        for line in _PATH.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip().lower()
            if line and not line.startswith("#"):
                out.add(line)
    return frozenset(out)


def is_disposable(email_or_domain: str) -> bool:
    d = (email_or_domain or "").rsplit("@", 1)[-1].lower().strip()
    if not d:
        return False
    ds = disposable_domains()
    if d in ds:
        return True
    parts = d.split(".")
    return any(".".join(parts[i:]) in ds for i in range(1, len(parts) - 1))
