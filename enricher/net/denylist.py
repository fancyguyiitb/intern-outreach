"""Hosts never fetched (config/denylist.yaml) and hosts restricted to a few listing paths."""
from __future__ import annotations

import re
from urllib.parse import urlparse

import tldextract

from ..config import load_denylist

_extract = tldextract.TLDExtract(suffix_list_urls=(), fallback_to_snapshot=True)  # offline, no network


def registrable_domain(host_or_url: str) -> str:
    """'https://www.Jobs.Lever.co/x' -> 'lever.co'; 'boards.greenhouse.io' -> 'greenhouse.io'."""
    s = (host_or_url or "").strip().lower()
    if "://" in s:
        s = urlparse(s).netloc
    s = s.split("@")[-1].split(":")[0].strip(".")
    ext = _extract(s)
    if ext.domain and ext.suffix:
        return f"{ext.domain}.{ext.suffix}"
    return s


class DeniedURL(Exception):
    pass


class Denylist:
    def __init__(self, data: dict | None = None):
        data = data if data is not None else load_denylist()
        self.denied: set[str] = {registrable_domain(d) for d in data.get("denied", [])}
        self.search_discard: set[str] = {registrable_domain(d) for d in data.get("search_discard", [])} | self.denied
        self.restricted: dict[str, list[re.Pattern]] = {
            registrable_domain(h): [re.compile(p) for p in pats] for h, pats in (data.get("restricted") or {}).items()
        }

    def is_denied_host(self, host: str) -> bool:
        return registrable_domain(host) in self.denied

    def check(self, url: str) -> None:
        """Raise DeniedURL if `url` must not be fetched."""
        p = urlparse(url)
        if p.scheme not in ("http", "https"):
            raise DeniedURL(f"unsupported scheme: {url}")
        host = p.netloc.split("@")[-1].split(":")[0].lower()
        reg = registrable_domain(host)
        if reg in self.denied:
            raise DeniedURL(f"deny-listed host: {host}")
        pats = self.restricted.get(reg)
        if pats is not None:
            path = p.path or "/"
            if p.query or p.fragment:
                raise DeniedURL(f"restricted host {host}: query strings not allowed")
            if not any(pt.search(path) for pt in pats):
                raise DeniedURL(f"restricted host {host}: path not allowed: {path}")

    def allowed(self, url: str) -> bool:
        try:
            self.check(url)
            return True
        except DeniedURL:
            return False

    def discard_search_result(self, url: str) -> bool:
        try:
            return registrable_domain(url) in self.search_discard
        except Exception:
            return True
