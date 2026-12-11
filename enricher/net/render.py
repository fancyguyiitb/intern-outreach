"""Playwright (Chromium) rendering for single-page apps: fallback only, max N concurrent, same
deny-list/robots/rate-limit checks as the fetcher, honest user agent, no stealth tricks."""
from __future__ import annotations

import asyncio
import logging
from urllib.parse import urlparse

from .fetcher import FetchBlocked, Fetcher

log = logging.getLogger("enricher.render")

_BLOCK_MARKERS = ("captcha", "unusual traffic", "access denied", "verify you are human", "are you a robot")


def looks_like_spa(html: str) -> bool:
    """True when the HTML has almost no visible text/links (the content comes from JS)."""
    from selectolax.lexbor import LexborHTMLParser as HTMLParser

    try:
        tree = HTMLParser(html)
    except Exception:
        return False
    for tag in ("script", "style", "noscript", "svg"):
        for n in tree.css(tag):
            n.decompose()
    body = tree.body
    text = body.text(separator=" ", strip=True) if body else ""
    links = len(tree.css("a[href]"))
    return len(text) < 400 and links < 8


class Renderer:
    def __init__(self, fetcher: Fetcher, max_concurrent: int = 2):
        self.fetcher = fetcher
        self.sem = asyncio.Semaphore(max(1, max_concurrent))
        self._pw = None
        self._browser = None
        self._lock = asyncio.Lock()

    async def _ensure(self):
        async with self._lock:
            if self._browser is not None:
                return
            from playwright.async_api import async_playwright

            self._pw = await async_playwright().start()
            self._browser = await self._pw.chromium.launch(headless=True)

    async def aclose(self) -> None:
        try:
            if self._browser:
                await self._browser.close()
            if self._pw:
                await self._pw.stop()
        except Exception as exc:
            log.debug("renderer close: %s", exc)
        self._browser = self._pw = None

    async def render(self, url: str, *, wait_selector: str | None = None, timeout_ms: int = 30_000,
                     rate_key: str | None = None, min_interval: float | None = None, robots: bool = True) -> str:
        """Return rendered HTML. Raises DeniedURL / RobotsDisallowed / FetchBlocked / Exception."""
        await self.fetcher.check_allowed(url, robots=robots)
        host = urlparse(url).netloc.lower()
        key = rate_key or host
        if min_interval:
            self.fetcher.limiter.set_interval(key, min_interval)
        await self._ensure()
        async with self.sem, self.fetcher.limiter.slot(key):
            self.fetcher.requests += 1
            context = await self._browser.new_context(
                user_agent=self.fetcher.user_agent, locale="en-IN", viewport={"width": 1280, "height": 900},
                java_script_enabled=True,
            )
            try:
                page = await context.new_page()
                # images/fonts/media are not needed for text extraction
                await page.route("**/*", lambda route: route.abort() if route.request.resource_type in ("image", "media", "font") else route.continue_())
                resp = await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                status = resp.status if resp else 0
                if status in (403, 429, 503):
                    await self.fetcher._log(url, status, 0, "render")
                    raise FetchBlocked(f"HTTP {status} (rendered) for {url}")
                if wait_selector:
                    try:
                        await page.wait_for_selector(wait_selector, timeout=min(timeout_ms, 15_000))
                    except Exception:
                        pass  # parse whatever is there; the caller decides
                else:
                    try:
                        await page.wait_for_load_state("networkidle", timeout=10_000)
                    except Exception:
                        pass
                html = await page.content()
                await self.fetcher._log(url, status, len(html), "render")
                low = html[:20000].lower()
                if any(m in low for m in _BLOCK_MARKERS) and len(html) < 60_000:
                    raise FetchBlocked(f"bot challenge page for {url}")
                return html
            finally:
                await context.close()
