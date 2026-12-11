"""HTML -> small text for the LLM (trafilatura main text, selectolax fallback), titles and links."""
from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse

from selectolax.lexbor import LexborHTMLParser as HTMLParser

_WS = re.compile(r"[ \t\r\f\v]+")
_NL = re.compile(r"\n{3,}")


def _clean(text: str) -> str:
    text = _WS.sub(" ", text)
    text = "\n".join(line.strip() for line in text.splitlines())
    return _NL.sub("\n\n", text).strip()


def visible_text(html: str) -> str:
    """All visible text, scripts/styles/nav removed (selectolax)."""
    try:
        tree = HTMLParser(html)
    except Exception:
        return ""
    for tag in ("script", "style", "noscript", "svg", "iframe", "template"):
        for n in tree.css(tag):
            n.decompose()
    body = tree.body or tree.root
    if body is None:
        return ""
    return _clean(body.text(separator="\n", strip=True))


def main_text(html: str, url: str | None = None) -> str:
    """Main article/content text. Falls back to all visible text when trafilatura finds nothing."""
    text = ""
    try:
        import trafilatura

        text = trafilatura.extract(html, url=url, include_comments=False, include_tables=True,
                                   include_links=False, favor_recall=True) or ""
    except Exception:
        text = ""
    if len(text) < 200:
        text = visible_text(html)
    return _clean(text)


def title_and_site(html: str) -> tuple[str, str]:
    """(<title>, og:site_name or application-name)."""
    try:
        tree = HTMLParser(html)
    except Exception:
        return "", ""
    t = tree.css_first("title")
    title = t.text(strip=True) if t else ""
    site = ""
    for sel in ('meta[property="og:site_name"]', 'meta[name="application-name"]', 'meta[property="og:title"]'):
        m = tree.css_first(sel)
        if m and m.attributes.get("content"):
            site = m.attributes["content"].strip()
            break
    return title, site


def links(html: str, base_url: str) -> list[tuple[str, str]]:
    """Absolute (href, anchor text) pairs for http(s) links, deduplicated, order kept."""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    try:
        tree = HTMLParser(html)
    except Exception:
        return out
    for a in tree.css("a[href]"):
        href = (a.attributes.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        absu = urljoin(base_url, href)
        p = urlparse(absu)
        if p.scheme not in ("http", "https"):
            continue
        absu = absu.split("#")[0]
        if absu in seen:
            continue
        seen.add(absu)
        out.append((absu, (a.text(strip=True) or a.attributes.get("aria-label") or a.attributes.get("title") or "")[:120]))
    return out


def same_site(url: str, domain: str) -> bool:
    host = urlparse(url).netloc.lower()
    return host == domain or host.endswith("." + domain)


def trim(text: str, max_chars: int) -> str:
    return text if len(text) <= max_chars else text[:max_chars]
