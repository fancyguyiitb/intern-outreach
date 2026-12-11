# Third-party code in the enricher

Both projects are MIT licensed. Pieces were ported (rewritten against our fetcher/DB), not vendored;
each ported module names its source in its docstring.

## arachnode — https://github.com/neill-dev/arachnode — MIT, (c) 2026 Vaibhav Sharma
| Taken | Into |
|---|---|
| Internshala listing selectors, selector-fallback style, "stop when a page redirects to one already seen" | `enricher/sources/jobboards/internshala.py` |
| Relative-date parsing ("3 days ago") | `enricher/sources/jobboards/relative_dates.py` |
| Naukri selector map (now applied to a rendered page) | `enricher/sources/jobboards/naukri.py` |
| ATS detection additions (`grnh.se` short links, Workday), scraper interface shape | `enricher/ats/detect.py`, `enricher/sources/jobboards/base.py` |
| Clearbit Autocomplete idea (also in coldreach) | `enricher/resolve/domain.py` |

Not taken: LinkedIn public-directory lookup, GitHub commit/org mining, user-agent rotation, the
microservices/Redis/Postgres/Ollama stack, its SMTP verifier (no catch-all test, fake sender), Wellfound/Glassdoor spiders.

## coldreach — https://github.com/dhruvmojila/coldreach — MIT, (c) 2024 Dhruv Mojila
| Taken | Into |
|---|---|
| Email extraction: mailto first, plain regex, obfuscated `[at]`/`(at)`/`&#64;`, asset-TLD and JS-escape filters, contact-page path list | `enricher/extract/emails.py`, `enricher/stages/s6_patterns.py` |
| Name parsing (accents, hyphens, suffixes), 12 email formats, shape-only format inference, companion formats | `enricher/extract/names.py` |
| MX lookup with A-record note | `enricher/verify/mx.py` |
| Syntax check (email-validator), disposable-domain gate and the blocklist file | `enricher/verify/syntax.py`, `enricher/verify/disposable.py`, `enricher/data/disposable_domains.txt` |
| Random-address catch-all probe | `enricher/verify/catchall.py` |
| Clearbit resolver + noise-domain list | `enricher/resolve/domain.py` |

Not taken: Holehe (third-party account enumeration), Reacher (Docker SMTP service), SpiderFoot/theHarvester,
WHOIS, Reddit/DuckDuckGo scraping, Groq query generation, `verify=False` TLS.

## Libraries
httpx, aiosqlite, dnspython, aiosmtplib, pydantic, openai, langsmith, selectolax, trafilatura, tldextract,
rapidfuzz, typer, fastapi, uvicorn, jinja2, playwright, pyyaml, email-validator, pypdf; tests: pytest,
pytest-asyncio, respx, aiosmtpd. UI loads htmx and SortableJS from public CDNs.
