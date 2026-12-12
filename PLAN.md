# Contact Enricher — Build Plan

A local, always-on pipeline that finds **Indian startups and Indian companies** hiring for the tech roles I choose, identifies **the right person to cold-email** at each one, finds their email address, **proves the address accepts mail**, and writes only proven contacts into the database my existing cold-email sender reads.

Runs on my laptop (Windows, Ryzen 7 5000, RTX 3050, 16 GB RAM) on native Windows Python, like the existing radar/emailer/tracker (decision 1 in `docs/enricher/decisions.md`; WSL2 was the original idea). No servers. No local LLMs — **all LLM work uses the OpenAI API**. Total running cost target: **≤ $5/month, hard-capped in code**.

---

> **Status 2026-12-12 (v2):** sheet-first (`Company_contacts.csv`), one process per agent, proof ladder (L1-L4) instead of
> SMTP-only verification, verified output in `sheets/Enriched_Contacts.csv`; see decisions 19-35.
>
> **Status 2026-12-11:** built on branch `feat/contact-enricher` as `enricher/` (`enricher.bat`). Where the build deviates from this plan, `docs/enricher/decisions.md` says why. Flows per phase: `docs/enricher/flows/README.md`.

## 0. Instructions for Claude Code (read first)

1. **Build in the phase order in §12.** Do not start a phase until the previous phase's acceptance tests pass.
2. **Never invent an API endpoint, URL, response shape, or price.** For every external source, make one live request during development, save a trimmed sample response to `tests/fixtures/`, and record the endpoint + date checked in `docs/sources.md`. If an endpoint does not behave as this plan says, stop and tell me.
3. **Ask me before these phases** (I'll provide the inputs):
   - Phase 0: result of the port 25 test, and a list of ~20 known-real and ~10 known-fake emails for verifier calibration.
   - Phase 2: my existing company database (CSV/export) and its column names.
   - Phase 2: my resume (PDF).
   - Phase 7: my sender's database type, schema for contacts, and whether it records bounces/replies.
4. **Hard rules (enforce in code, with tests):**
   - Never fetch any URL on the deny-list (§9.4). **LinkedIn is not used anywhere**: never fetched, never queried (`site:linkedin.com` queries are banned), and LinkedIn URLs/snippets that appear in search results are dropped before parsing.
   - Job boards (Internshala, Naukri, §5.1) are read **logged-out, listing pages only, robots.txt-respected**. The pipeline never logs in, never holds cookies/session tokens for them, and never calls their internal APIs.
   - Never write a contact to the `ready` state unless it passed verification (§8). No exceptions, no "probably fine".
   - Never exceed the monthly budget caps (§10). When a cap is hit, the stage pauses; it does not fail open.
   - Never attempt to evade mail-server protections (no IP rotation, no proxies, no fake HELO identities, no retry storms). A server that won't confirm an address → `parked`, done.
5. After finishing each phase, write a short **flow summary** in `docs/flows/<phase>.md` in this format: `1. job enters here → 2. this checks → 3. writes that`. Name the functions involved. I read flows, not lines.
6. Keep everything in one Python process (asyncio). Do not introduce Redis, Celery, Kafka, Postgres, or Docker for the core pipeline.

---

## 1. How it works (plain flow)

```
1. Profile        → I choose roles, keywords, company types, contact targets (web UI). Resume → skills profile.
2. Company finder → workers pull Indian companies from sources (§5), incl. Internshala/Naukri listings
                    (companies hiring right now) → normalise to one domain each → dedupe.
3. Opening finder → for each company: find its careers system, fetch open roles, score them against my profile.
4. Classifier     → is it Indian? startup / scaleup / established? remote/intern friendly? → company score.
5. People finder  → decide WHO to contact (by company type) → find name + title with a source URL.
6. Email finder   → learn the company's email pattern → generate candidate addresses for each person.
7. Verifier       → ask the company's mail server whether the mailbox exists (no email sent).
8. Writer         → proven → `ready` → exported to my sender. Unproven → `parked` (never sent).
9. Feedback       → bounces/replies from my sender correct patterns and scores.
```

Every step is a **stage**. Every unit of work is a row in a **job queue table** in SQLite. Workers (asyncio tasks) claim jobs, do one stage, and enqueue the next stage's job. If the laptop restarts, unfinished jobs are still in the table and resume.

---

## 2. Tech stack

| Concern | Choice | Why |
|---|---|---|
| Runtime | Python 3.13 on **native Windows**, own venv `.\.venv` | same as the existing tools; the tracker's `..\.venv` is never touched |
| Env / deps | `pip` + `enricher/requirements.txt` | matches the repo's other packages |
| HTTP | `httpx` (async, HTTP/2) | one client, connection pooling |
| JS-heavy pages | `playwright` (Chromium), max 2 concurrent, fallback only | some careers pages are single-page apps |
| HTML → text | `selectolax` (links/structure), `trafilatura` (main text) | fast, small text for LLM |
| Domains | `tldextract` | registrable domain normalisation |
| DNS / MX | `dnspython` (async resolver) | MX lookups for verification |
| Email syntax | `email-validator` | RFC check + normalisation before any probe (from coldreach) |
| SMTP probe | `aiosmtplib` (EHLO/MAIL/RCPT/QUIT only) | §8 |
| DB | SQLite (WAL mode) via `aiosqlite` | single file, zero ops |
| Models / validation | `pydantic` v2 | typed rows + LLM output schemas |
| LLM | `openai` SDK, **Structured Outputs** (JSON schema) | §7 |
| Tracing | `langsmith` (`wrap_openai`) | cost/latency per stage |
| Fuzzy matching | `rapidfuzz` | names, company names |
| CLI | `typer` | `enricher run`, `enricher status`, … |
| UI | `FastAPI` + Jinja2 + HTMX + SortableJS | drag-and-drop presets, no build step |
| Tests | `pytest`, `pytest-asyncio`, `respx` (HTTP mocks) | offline, deterministic |

---

## 3. Repository layout

```
enricher/
  README.md                  ← this file
  pyproject.toml
  .env.example               ← OPENAI_API_KEY, LANGSMITH_API_KEY, BRAVE_API_KEY, HUNTER_API_KEY
  config/
    settings.yaml            ← concurrency, rate limits, budgets, prices, feature flags
    profile.yaml             ← active search profile (written by UI too)
    presets/*.yaml           ← saved profiles ("AI Eng – startups – remote")
    denylist.yaml            ← domains never fetched
  data/
    enricher.db              ← SQLite
    inputs/                  ← my company DB export, resume.pdf
    exports/                 ← CSV exports
  src/enricher/
    main.py                  ← Typer CLI entrypoint
    orchestrator.py          ← starts workers per stage, graceful shutdown, pause/resume
    db/{schema.sql, repo.py, migrations/}
    queue.py                 ← claim/complete/fail/retry jobs
    budget.py                ← ledgers + hard caps (OpenAI, Brave, Hunter)
    net/{fetcher.py, robots.py, ratelimit.py, render.py, denylist.py}
    llm/{client.py, prompts/, schemas.py, cache.py}
    search/{base.py, brave.py}
    sources/{seed_csv.py, funding_news.py, yc.py, hn_hiring.py, sitemap_careers.py}
    sources/jobboards/{base.py, internshala.py, naukri.py, relative_dates.py}
    resolve/{clearbit.py, guess.py}         ← company name → domain
    extract/{emails.py, names.py}           ← email regex/obfuscation, name normalisation
    ats/{detect.py, greenhouse.py, lever.py, ashby.py, workable.py, html_generic.py}
    stages/{s0_profile.py, s1_discover.py, s2_resolve_domain.py, s3_openings.py,
            s4_classify.py, s5_people.py, s6_patterns.py, s7_verify.py, s8_score_export.py,
            s9_feedback.py}
    verify/{syntax.py, disposable.py, mx.py, smtp_probe.py, classify_reply.py, catchall.py, hunter.py}
    data/disposable_domains.txt             ← throwaway-domain blocklist
    export/{base.py, csv_adapter.py, sender_adapter.py}
    ui/{app.py, templates/, static/}
  tests/{unit/, integration/, fixtures/}
  docs/{sources.md, flows/, decisions.md, third_party.md}   ← third_party.md: MIT attributions (§16)
```

---

## 4. Data model (SQLite)

All tables have `created_at`, `updated_at`. Every fact that came from the web stores `source_url` and `fetched_at` (**provenance is mandatory**).

```sql
companies(
  id INTEGER PK, name TEXT, domain TEXT UNIQUE,          -- registrable domain, lowercase
  is_indian INTEGER, india_evidence TEXT,                 -- JSON list of signals + URLs
  company_type TEXT CHECK(company_type IN ('startup','scaleup','established','unknown')),
  size_hint TEXT, funding_stage TEXT, last_funding_date TEXT,
  ats_type TEXT, ats_slug TEXT, careers_url TEXT,
  stack_tags TEXT,                                        -- JSON list
  company_score REAL, status TEXT,                        -- new|resolved|classified|rejected
  reject_reason TEXT, sources TEXT                        -- JSON list of {source, url}
)

openings(
  id PK, company_id FK, title TEXT, location TEXT, is_remote INTEGER, is_internship INTEGER,
  url TEXT UNIQUE, posted_at TEXT, description_text TEXT,
  source TEXT,                       -- ats:greenhouse|ats:lever|…|internshala|naukri|hn|yc
  skills TEXT, stipend TEXT,         -- skills = JSON list from board tags
  role_match REAL, match_reasons TEXT, first_seen TEXT, last_seen TEXT
)

people(
  id PK, company_id FK, full_name TEXT, first_name TEXT, last_name TEXT,
  title TEXT, role_bucket TEXT,      -- founder|cto|eng_head|eng_manager|tech_lead|recruiter|other
  source_url TEXT, evidence TEXT, confidence REAL,
  UNIQUE(company_id, full_name)
)

email_patterns(
  domain TEXT PK, pattern TEXT, confidence REAL,
  evidence TEXT,                     -- JSON: known addresses + where seen
  mx_host TEXT, mx_provider TEXT,    -- google|microsoft|zoho|other
  is_catch_all INTEGER, verifier_reliable INTEGER, last_checked TEXT
)

contacts(
  id PK, person_id FK NULL, company_id FK, email TEXT UNIQUE,
  contact_type TEXT,                 -- person|published_generic (careers@, founders@)
  origin TEXT,                       -- published|pattern_guess|seed_db|hunter
  origin_url TEXT,
  state TEXT CHECK(state IN ('candidate','ready','parked','invalid','exported','suppressed')),
  verify_result TEXT,                -- valid|invalid|catch_all|unknown|blocked
  verify_detail TEXT,                -- SMTP code + enhanced code + short text
  verified_at TEXT, priority REAL, exported_at TEXT
)

jobs(
  id PK, stage TEXT, entity_type TEXT, entity_id INTEGER,
  status TEXT CHECK(status IN ('queued','running','done','failed','dead')),
  priority INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0,
  run_after TEXT, locked_by TEXT, locked_at TEXT, last_error TEXT,
  UNIQUE(stage, entity_type, entity_id)                   -- idempotent enqueue
)

llm_cache(key TEXT PK, model TEXT, response_json TEXT)   -- key = sha256(model+prompt_version+input)
ledger(id PK, service TEXT, units REAL, cost_usd REAL, stage TEXT, ts TEXT)
fetch_log(url TEXT, status INTEGER, bytes INTEGER, ts TEXT)  -- for robots/rate audits
events(id PK, email TEXT, kind TEXT, ts TEXT, raw TEXT)      -- bounce|reply|unsubscribe from sender
suppression(email_or_domain TEXT PK, reason TEXT, ts TEXT)   -- never contact again
```

**Queue mechanics:** claim with a single `UPDATE jobs SET status='running', locked_by=?, locked_at=now WHERE id = (SELECT id FROM jobs WHERE stage=? AND status='queued' AND run_after<=now ORDER BY priority DESC, id LIMIT 1) RETURNING *`. On startup, jobs stuck `running` for >15 min go back to `queued`. Failures: exponential backoff (1m, 5m, 30m, 2h, 12h); after 5 attempts → `dead` with `last_error`.

**Concurrency model:** one process, one writer connection guarded by an asyncio lock, short transactions. Workers are asyncio tasks; per-stage concurrency comes from `settings.yaml`. Blocking parse work uses `asyncio.to_thread`.

---

## 5. Sources (in priority order)

| # | Source | How | Notes |
|---|---|---|---|
| 1 | **My company DB** | CSV import (`sources/seed_csv.py`) | Seed companies + any known emails → instant email-pattern evidence (`known_emails`). Columns are auto-mapped (override in `data/enricher/seed_mapping.yaml`). **Built as evidence-only by default** (`sources.seed_enqueue: false`): these companies were already contacted, so they are not re-enriched or re-verified unless the flag is flipped (decisions 5–6). |
| 2 | **Internshala + Naukri job listings** (§5.1) | Logged-out listing pages for each profile role → `{company, role, location, skills, stipend, posted_at, url}` | Strongest "hiring right now" signal, Indian by default. Gives company + opening, **never contacts** (no recruiter data is collected). |
| 3 | **Indian funding news** (Entrackr weekly funding reports, Inc42 "Funding Galore") | Fetch listing pages (respect robots.txt) → LLM extracts `{startup_name, amount, stage, date, founders_mentioned}` | Recently funded = hiring signal. Re-check weekly. |
| 4 | **YC directory** (community-maintained JSON, e.g. the `yc-oss/api` GitHub project) | Filter to India HQ | Gives founder names directly. **Verify URL/shape in Phase 2.** |
| 5 | **HN "Who is hiring?"** | HN Algolia API (`hn.algolia.com/api/v1`) for the monthly thread, then its comments | Filter to India/remote. Emails in posts are `origin=published`. |
| 6 | **Company websites** | `/careers`, `/jobs`, `/about`, `/team`, `/contact`, sitemap.xml | Team pages, published emails, ATS links. |
| 7 | **Brave Search API** | Only to fill gaps: resolve a domain, find careers page, find people (§6.5) | Monthly free credit only; hard cap (§10). |

### 5.1 Job boards: Internshala and Naukri (`sources/jobboards/`)

Ported from arachnode's `scraper-service/scrapers/` (MIT, §16) and rewritten to use our fetcher, so robots.txt, rate limits and the deny-list all apply.

**Common rules (enforced in code + tests):**
- Logged-out only. No accounts, cookies or session tokens. The new Internshala/Naukri accounts are for **me to use by hand** (applying, reading full JDs), never for the pipeline.
- Listing pages only. Internshala's robots.txt disallows `/job/details/`, `/internship/details/`, `/*/search/`, `/api/` and any URL with `?`. Naukri disallows `/alljobs/job/` and others. Our robots checker enforces this; there's a unit test per site using a saved robots.txt fixture.
- Honest User-Agent (same as §9.1). **No user-agent rotation, no proxies, no CAPTCHA solving.** On a 403, 429 or CAPTCHA page, pause that board for 24 h and log it. Never retry around it.
- Per-board limits in `settings.yaml`: 1 request / 6 s, 1 concurrent, `max_pages_per_role: 3`, `max_requests_per_day: 150`. Board runs are scheduled once a day, not continuously.
- Extract only company, role, location, skills, stipend/salary, posted date, listing URL. No recruiter names, phone numbers or emails, even if visible.

**Internshala** (`internshala.py`). Checked live on 2026-12-11: plain `httpx` returns server-rendered cards.
- URLs: `https://internshala.com/internships/{role-slug}-internship/` and `https://internshala.com/jobs/{role-slug}-jobs/`, page N = `…/page-N/`.
- Card selector `div.individual_internship`. Keep arachnode's fallback selector lists (title, company, location, skills, stipend) in one `SELECTORS` dict so layout changes are a one-line fix.
- Stop paginating when a page has 0 cards **or** redirects to an already-seen URL (arachnode's trick: Internshala redirects past-the-end pages to page 1).
- `relative_dates.py`: "today / yesterday / 3 days ago / 2 weeks ago" → ISO date (from arachnode).

**Naukri** (`naukri.py`). Checked live on 2026-12-11: plain `httpx` returns a Next.js shell with **no job cards**, so arachnode's httpx scraper does not work.
- Use Playwright (already in the stack, max 2 concurrent) to render the public search page `https://www.naukri.com/{role-slug}-jobs?pageNo=N`, then parse the rendered DOM. Selectors start from arachnode's (`div.srp-jobtuple-root`, `a.title`, `a.comp-name`, …) and must be re-verified against a saved fixture.
- Do **not** call `naukri.com/jobapi/...` directly. It requires copying their app's private headers, which amounts to impersonating their client.
- If the rendered page shows a bot challenge, the board is set to `disabled` and the UI shows a banner. Naukri is a nice-to-have, not a dependency.

**Hand-off:** each listing becomes a `discover` item (`source=internshala|naukri`, `extra.opening={…}`). The company goes through domain resolution as usual, and the opening is stored in `openings` with `source` set, so the role-match score can use it before the careers page is even crawled.

**ATS (careers system) handling** — detect from links on the careers page / redirects:

| ATS | Detection pattern | Fetch method |
|---|---|---|
| Greenhouse | `boards.greenhouse.io/{slug}`, `job-boards.greenhouse.io/{slug}`, short links `grnh.se/…` (follow redirect, then match) | Public API `boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true` |
| Lever | `jobs.lever.co/{slug}` | Public API `api.lever.co/v0/postings/{slug}?mode=json` |
| Ashby | `jobs.ashbyhq.com/{slug}` | Public API `api.ashbyhq.com/posting-api/job-board/{slug}` |
| Workable | `apply.workable.com/{slug}` | Widget API checked 2026-12-11: returns `jobs: []` for every account tried → **HTML extractor** (client kept for when the feed answers) |
| Workday | `*.myworkdayjobs.com/…` (detection from arachnode) | `html_generic.py` for now; mostly large companies |
| Keka, Zoho Recruit, Darwinbox, greytHR, others | host patterns (`*.keka.com/careers`, `*.zohorecruit.*`, `*.darwinbox.in`, …) — collect real examples into fixtures first | `html_generic.py`: render if needed, LLM extracts job list |
| Own page / Notion / Google Form | fallback | `html_generic.py` |

---

## 6. Stage specs

Each stage: **input job → work → output rows → next jobs**. All stages are idempotent (safe to re-run).

### 6.0 Profile (`s0_profile.py`)
- Resume PDF → text → `gpt-5-mini` → `skills_profile.json`: `{skills[], languages[], frameworks[], domains[], seniority, projects[{name, stack[], one_line}], suggested_roles[]}`. I review/edit it in the UI.
- `profile.yaml` (edited in UI):
  ```yaml
  roles: ["AI Engineer Intern", "Backend Intern", "ML Engineer Intern"]
  keywords_include: ["LLM", "LangGraph", "Python", "AWS", "Kubernetes"]
  keywords_exclude: ["Sales", "Marketing", "Unpaid"]
  employment: ["internship"]
  work_mode: ["remote"]                     # remote | hybrid | onsite
  locations_ok: ["India", "Remote"]
  company_types: ["startup", "scaleup", "established"]   # order = preference
  contact_targets:                          # who to email, by company type, ranked
    startup:     ["founder", "cto", "eng_head"]
    scaleup:     ["eng_head", "eng_manager", "tech_lead"]
    established: ["eng_manager", "tech_lead"]
  max_contacts_per_company: 2
  include_no_opening_companies: true        # funded+stack-match startups without posted internships
  ```

### 6.1 Discover (`s1_discover.py`)
- Each source adapter yields `{name, domain?, source, source_url, extra}`.
- Upsert into `companies`; if `domain` missing → enqueue `resolve_domain`.

### 6.2 Resolve domain (`s2_resolve_domain.py`)
1. **Clearbit Autocomplete** (`resolve/clearbit.py`; free, no key; used by both arachnode and coldreach): `GET https://autocomplete.clearbit.com/v1/companies/suggest?query={name}`. Checked live 2026-12-11: returns `[{name, domain, logo}]`. Take suggestions whose `name` fuzzy-matches ≥ 90. It often returns several domains for one company (e.g. `razorpay.com`, `razorpay.co`, …), so keep the top 2 as candidates. Max 1 req/s. **Only a candidate source**: every result still goes through the homepage check in step 3.
2. Cheap guesses: `{slug}.com`, `.in`, `.ai`, `.io`, `.co`, `.co.in`.
3. For each candidate that resolves and returns 200: fetch the homepage and check name similarity (rapidfuzz on `<title>`, og:site_name) ≥ threshold. Reject noise domains (social sites, news, aggregators, job boards; list taken from coldreach's `_NOISE_DOMAINS` plus the deny-list).
4. Still nothing → Brave search `"{name}" startup India` (1 query), take the top non-aggregator result, run the same check.
5. Fail → `status=rejected, reject_reason=no_domain`.

### 6.3 Openings (`s3_openings.py`)
1. Find careers page (homepage links + common paths + sitemap).
2. Detect ATS (§5 table) → fetch jobs.
3. Store openings; prefilter by keywords/exclusions (free), then `gpt-5-nano` scores remaining ones against the skills profile → `role_match` 0–1 + reasons.
4. Re-run per company every 7 days (update `last_seen`; closed roles stop counting).

### 6.4 Classify (`s4_classify.py`) — one `gpt-5-nano` call per company
Input: trimmed text of homepage + about + careers + opening locations + source signals (funding news, YC).
Output schema:
```json
{"is_indian": true, "india_evidence": ["registered office Mumbai (about page)", "jobs in Bengaluru"],
 "company_type": "startup", "size_hint": "11-50", "funding_stage": "seed",
 "remote_friendly": true, "takes_interns_signal": true,
 "stack_tags": ["python","aws","llm"], "confidence": 0.82}
```
- `is_indian=false` or low confidence on India → `rejected` (not Indian), unless confirmed by a source that is India-only (e.g. Indian funding news).
- Low overall confidence (<0.6) → one retry with `gpt-5-mini`.
- `company_score` = weighted mix of type preference, funding recency, stack overlap with my profile, remote/intern signals, best `role_match`.
- Only companies above `settings.min_company_score` continue to People.

### 6.5 People (`s5_people.py`) — cheapest source first, stop when targets are filled
1. Already known (YC founders, funding-news founders, HN poster).
2. Company site: team/about/leadership pages, engineering blog authors → `gpt-5-nano` extracts `{full_name, title, source_url}`.
3. Brave search snippets (max 2 queries per company), e.g. `"{company}" founder OR CTO OR "head of engineering"`, `"{company}" co-founder interview`. **No `site:linkedin.com` queries; results from linkedin.com are discarded before parsing.** Useful non-LinkedIn hits are funding news (Entrackr/Inc42/YourStory), podcasts and talks, the company's own blog, and Crunchbase-style snippets. Read titles and snippets only. Fetch a result URL only if it is on the company's own domain or an allowed news site, and it passes the fetcher's checks.
4. Map titles → `role_bucket`; keep only buckets in `contact_targets` for this company type; rank; keep top N (`max_contacts_per_company`).
- Every person row needs a `source_url`. Names without a source are discarded.

### 6.6 Email patterns + candidates (`s6_patterns.py`)
1. **Collect known addresses at the domain:** seed DB, `mailto:` links, team/contact/press/careers pages, HN posts, `/.well-known/security.txt`. Separate personal-looking (`priya.s@`) from generic (`careers@`, `hello@`).
   - `extract/emails.py` is ported from coldreach's `sources/web_crawler.py`. It extracts from `mailto:` hrefs first, then a plain email regex, then obfuscated forms (`[at]`, `(at)`, ` at `, `&#64;`). It drops "emails" whose TLD is an asset extension (`icon@2x.png`) and JS unicode-escape artifacts (`u003c…@`), and keeps only addresses at the company's domain or its subdomains.
   - Page list to try (homepage plus links found on it): `/contact(-us)`, `/about(-us)`, `/team`, `/our-team`, `/people`, `/leadership`, `/company`, `/careers`, `/press`. Each address records which page type it came from, since a contact or team page is stronger evidence than the footer.
   - Unlike coldreach, we **don't** disable TLS verification (`verify=False`). Sites with broken certificates are skipped.
2. **Infer pattern** from personal-looking known addresses whose owner's name we know: test each template (`{first}`, `{first}.{last}`, `{first}{last}`, `{f}{last}`, `{f}.{last}`, `{first}{l}`, `{first}_{last}`, `{first}-{last}`, `{last}.{first}`, `{last}{f}`, `{last}`) and pick the one that explains the most examples. Confidence = examples explained / examples.
   - If we have addresses but **no owner names**, fall back to coldreach's shape classifier (`most_likely_format`: dot position, initial length). Its result is capped at confidence 0.4 because it's a guess from shape alone.
3. **Candidates per person:** if the pattern is known → that one candidate, plus at most one "companion" format (coldreach's table: `first.last`↔`flast`, `f.last`→`first.last`, `first`→`first.last`) when the pattern's confidence is < 0.8. If unknown → top 3 templates by prior (startups: `{first}`, `{first}.{last}`, `{f}{last}`; larger companies: `{first}.{last}`, `{f}{last}`, `{first}`).
   - `extract/names.py` is ported from coldreach's `generate/patterns.py` (`_parse_name`): strip accents, split hyphenated names, drop suffixes (Jr, Sr, III, PhD…), use the first and last tokens. Indian-name additions on top:
     - Drop honorifics (`Mr`, `Ms`, `Dr`, `CA`, `Er`, `Adv`, `Prof`).
     - Treat leading initials as initials, not first names: "R. Karthik" → first=`karthik`, last-initial=`r`.
     - Single-token names produce only `{first}` candidates.
     - Unit tests cover at least 20 real Indian name shapes.
4. **Published generic addresses** (`careers@`, `hiring@`, `founders@`, `jobs@`) found on the company's own site become `contact_type=published_generic` contacts (lower priority fallback).
   - Optional, flag `guess_generic_hiring_addresses` (default **false**): when a company has no person contact, also generate `careers@`, `hr@`, `jobs@`, `hiring@`. These may reach `ready` **only** with an SMTP `valid` on a non-catch-all domain, never on MX alone. (Idea from coldreach's `generate_role_emails`, narrowed to hiring inboxes only, no `sales@` or `info@`.)
5. **Personal emails:** only if the person published it themselves on a page we fetched (personal site, talk slides, HN post). Never guessed. Never gmail/yahoo pattern guessing.

### 6.7 Verify (`s7_verify.py`) — see §8.

### 6.8 Score + export (`s8_score_export.py`)
- `priority = 0.35*company_score + 0.25*best_role_match + 0.25*contact_fit (role_bucket rank) + 0.15*email_confidence`.
- Dedupe against: existing sender contacts (by email and by name+domain), `suppression`, already-exported.
- Re-verify any `ready` contact older than `settings.reverify_days` (default 30) right before export.
- Export via adapter (§11).

### 6.9 Feedback (`s9_feedback.py`)
- Pull events from sender (adapter). Hard bounce → contact `invalid`, add to `suppression`, lower pattern confidence; if a domain's bounce count ≥ 2 → `verifier_reliable=0` for that domain and move its un-exported `ready` contacts to `parked`.
- Reply/unsubscribe → `suppression` for that email (never re-export).

---

## 7. LLM usage (OpenAI only)

| Task | Model | Notes |
|---|---|---|
| Funding article → startup list | `gpt-5.4-nano` | |
| Opening ↔ profile match | `gpt-5.4-nano` | keyword prefilter first; one call per company for ≤15 roles |
| Company classify | `gpt-5.4-nano` → `gpt-5.4-mini` on low confidence | |
| People extraction | `gpt-5.4-nano` | |
| Resume → skills profile | `gpt-5.4-mini` | once |

Rules:
- **Structured Outputs** with a pydantic-generated JSON schema for every call. Invalid → one repair retry → fail the job.
- Lowest reasoning effort the model supports; short `max_output_tokens`.
- Input text trimmed to `settings.llm_max_input_tokens` (default 3,000) using trafilatura main text.
- **Cache** every call in `llm_cache`; prompts carry a `PROMPT_VERSION` so edits invalidate the cache.
- **Batch API** (half price, async) for non-urgent bulk jobs (classification backfills) behind a flag `use_batch_api`.
- **LangSmith:** wrap the client with `langsmith.wrappers.wrap_openai`; set `LANGSMITH_TRACING=true`, `LANGSMITH_PROJECT=contact-enricher`; attach `metadata={"stage": ..., "company_id": ...}` on each call.
- Prices live in `settings.yaml`. Checked 2026-12-11 on developers.openai.com/api/docs/pricing: `gpt-5.4-nano` $0.20 in / $1.25 out per 1M tokens; `gpt-5.4-mini` $0.75 / $4.50. `gpt-5-nano`/`gpt-5-mini` still answer on the API but are no longer priced there, so the 5.4 models are the defaults (`docs/enricher/sources.md`). Reasoning effort: `none` on 5.4 models, `minimal` on 5 models (the client falls back automatically).

---

## 8. Email verification (the "everything in the DB is true" guarantee)

**What it is:** every email server publishes an **MX record** (a DNS entry naming the server that receives mail for a domain). We connect to that server on **port 25**, run the opening of the mail conversation — `EHLO` (hello), `MAIL FROM` (sender), `RCPT TO` (recipient) — read whether the server accepts the recipient, then `QUIT` **before any message is sent**.

**Free pre-gates per address (no network, from coldreach `verify/syntax.py` + `verify/disposable.py`):**
- `email-validator` syntax check and normalisation. Fail → `invalid`.
- Disposable-domain blocklist (`data/disposable_domains.txt`, copied from coldreach). Hit → `invalid`.
- Free-mail domain (gmail, yahoo, outlook, rediffmail…) without `origin=published` → dropped. We never guess personal addresses.

**Steps per domain (cached in `email_patterns`):**
1. MX lookup (async, sorted by preference, as in coldreach `dns_check.py`). If there's no MX but an A record exists (RFC 5321 fallback) → treat as `unknown`, i.e. parked, not invalid. NXDOMAIN, or no MX and no A → all candidates `invalid`.
2. Provider from MX host (`google`, `microsoft`, `zoho`, `other`).
3. **Catch-all test:** probe a random address (`zz-{random12}@domain`). Accepted → domain is catch-all → every guess at this domain is unprovable.

**Steps per candidate:**
4. Probe `RCPT TO:<candidate>`; classify with `classify_reply.py`:

| Server reply | Result |
|---|---|
| 250 / 251 and domain not catch-all | `valid` |
| 550/551/553 with "user unknown / no such user / does not exist / mailbox unavailable / 5.1.1 / 5.1.10" | `invalid` |
| 5xx mentioning blocklist / spamhaus / policy / "client host rejected" / reputation | `blocked` (our IP was refused — says nothing about the address) |
| 4xx (greylisting / try later) | `unknown` → retry once after 15 min, then `unknown` |
| timeout / connection refused | `unknown` |

5. If the pattern was unknown and the first candidate is `invalid`, try the next candidate (max 3 probes per person).

**State rules:**
- `valid` → `ready`.
- `origin=published` (person or company published the address on its own page, URL stored) + MX exists + not `invalid` on probe → `ready`.
- `catch_all`, `unknown`, `blocked` → `parked`. **Never exported.**
- Optional: `hunter.py` checks the top-priority parked contacts using Hunter's free monthly credits; Hunter "deliverable" → `ready` with `origin=hunter`. Budget-capped (§10).
- Setting `allow_catchall_with_strong_pattern` exists but is **false by default and must stay false** unless I change it.

**Politeness / safety (enforced in `smtp_probe.py`):**
- One connection at a time per MX host; ≤ `settings.smtp.max_probes_per_domain_per_hour` (default 10); ≤ `max_probes_per_hour` total (default 120).
- `EHLO` name and `MAIL FROM` from settings (a real address I own). No rotating identities, no proxies.
- If a provider starts returning `blocked` for 3 consecutive probes → pause probes to that provider for 6 h.

**Considered and rejected for verification:**
- *Reacher* (self-hosted Rust SMTP verifier that coldreach calls over HTTP). Good at provider quirks, but it needs Docker, adds a second process, and doesn't fix a blocked port 25. Keep our own `smtp_probe.py` so we control the rate limits and reply classification exactly. Revisit only if our Phase 0 numbers are bad on Microsoft 365 domains.
- *Holehe* (coldreach's "is this email registered on 120+ sites" check). It works by poking other sites' signup and password-reset endpoints. That's account enumeration against third parties, so it's not used.
- *arachnode's verifier*. It counts any `250` as verified without a catch-all test and uses a fake `MAIL FROM`. Both break §8, so it's not reused.

**Two verification modes (chosen in Phase 0):**
- `smtp` (port 25 open from my network): full flow above.
- `no_smtp` (port 25 blocked): only `published` addresses (MX-checked) and Hunter-verified addresses can reach `ready`; everything else is `parked`. Pipeline still runs, yield is lower.

---

## 9. Networking, politeness, compliance

### 9.1 Fetcher (`net/fetcher.py`)
- Single shared `httpx.AsyncClient`, honest User-Agent: `ContactEnricher/0.1 (+mailto:<my email>)`.
- Respects `robots.txt` (cached 24 h) including `Crawl-delay`, with an own RFC 9309 parser (`*`/`$` wildcards, blank lines inside a group): Python's `urllib.robotparser` silently drops Internshala's `User-Agent: *` group.
- Per-host rate limit: default 1 request / 3 s, max 2 concurrent per host.
- Timeouts 15 s; max body 3 MB; only `text/html`, `application/json`, `application/xml`.
- Conditional GET (ETag/Last-Modified) cache for re-crawls.
- Playwright render only when the HTML has no meaningful text/links (SPA detection), max 2 concurrent.

### 9.2 Search (`search/brave.py`)
- Behind a `SearchProvider` interface so it can be swapped.
- Requests ≤ 1/s. Every call written to `ledger`. Hard monthly cap (§10).

### 9.3 Data handling
- Store only: name, title, work email, company, source URLs, verification result. No phone numbers, no home addresses, no social profiles beyond the source URL.
- `suppression` is checked at every export.

### 9.4 Deny-list (`config/denylist.yaml`) — never fetched, test-enforced
`linkedin.com` (and `lnkd.in` short links), `wellfound.com`, `angel.co`, `instahyre.com`, `cutshort.io`, `glassdoor.*`, `indeed.*`, `apollo.io`, `rocketreach.co`, `zoominfo.com`, `github.com` (no email harvesting from GitHub, per GitHub's acceptable use policy; this rules out the GitHub commit-email and org-member mining that both arachnode and coldreach do).

**Restricted, not denied:** `internshala.com` and `naukri.com` are allowed **only** through `sources/jobboards/` under the §5.1 rules. A path allow-list per board is enforced by the fetcher: Internshala `/internships/*`, `/jobs/*`; Naukri `/*-jobs*`. Any other path on these hosts is treated as denied.

---

## 10. Budget caps (`budget.py`)

| Service | Default monthly cap | Behaviour at cap |
|---|---|---|
| OpenAI | **$4.00** (leaves $1 margin) | LLM stages pause until next month; UI shows banner |
| Brave Search | `brave_monthly_queries` = number covered by the free credit (verify in Phase 1; ~1,000 at time of writing) | search-dependent steps pause; others continue |
| Hunter | 50 credits | Hunter checks stop |

- Cost computed locally from token usage × price table *before* recording in `ledger`; check cap **before** each call using a conservative estimate.
- Daily soft cap = monthly cap / days in month × 1.5 so one night can't burn the month.

---

## 11. Export to my sender

- `export/base.py` defines `SenderAdapter` with `existing_contacts()`, `write_ready(contacts)`, `pull_events(since)`.
- `csv_writer.py` (default, works now): rebuilds **`data/enricher/connections.csv`** (every contact ever found, ready first, proof columns: `person_source_url`, `email_source_url`, `verify_detail`, `personalization_hooks`, …) every 15 minutes and on shutdown, and appends verified people to **`data/enricher/connections_ready.csv`** in the emailer's exact format (`Name, Company, Email, Status`), never overwriting a `Status` the emailer wrote. Atomic temp-file writes; a file locked by Excel is skipped until the next cycle.
- `personalization_hooks`: 1–2 short factual lines for my email template (e.g. "Raised seed round, Nov 2026 (Entrackr)", "Hiring backend intern — Python/AWS"), each with its source.
- `sender_adapter.py`: read-only bridge to the existing tools: dedupe against `sheets/Company_DB.csv`, `sheets/Startup_Contacts.csv` and `data/outreach.db` (`contacts`), and bounce/reply events from `outreach.db` (`messages.direction='bounce' AND bounce_final=1`, `contacts.status IN (replied, interested, interviewing, offer, dead_end, bounced)`). Wiring the ready CSV into the tracker is a one-line `TRACKER_SHEETS` change after the merge.

---

## 12. Build phases + acceptance tests

### Phase 0 — Preflight (decides verification mode)
- Script `enricher preflight`:
  - `nc -vz gmail-smtp-in.l.google.com 25` equivalent in Python (connect + read banner) against 3 providers' MX hosts.
  - Probe my calibration list (≈20 real, ≈10 fake addresses I provide).
- **Accept when:** report printed with per-provider results; real addresses → `valid` ≥ 90 % on non-catch-all domains; fakes → never `valid`. Write the chosen mode (`smtp`/`no_smtp`) to `settings.yaml` and the numbers to `docs/decisions.md`.

### Phase 1 — Skeleton
- Config loading, schema + migrations, queue (claim/complete/retry/dead, stale-lock recovery), fetcher (robots, rate limit, deny-list), budget ledger, OpenAI client with cache + LangSmith, Brave client, CLI (`run`, `pause`, `status`, `budget`).
- **Accept when:** unit tests for queue idempotency (double enqueue = 1 job), stale-lock recovery, deny-list blocks `https://www.linkedin.com/in/x`, robots disallow respected, budget cap blocks a call that would exceed it, LLM cache hit avoids a second paid call. `enricher status` shows per-stage counts.

### Phase 2 — Profile + discovery
- Resume → skills profile; profile.yaml; seed CSV import with column mapping; Internshala + Naukri adapters (§5.1); funding news, YC, HN adapters; domain resolution (Clearbit → guesses → Brave).
- **Accept when:**
  - Seed import loads N rows with 0 crashes and reports unmapped columns.
  - Each source adapter has a fixture-based test. Internshala and Naukri fixtures are saved rendered pages, plus a robots.txt fixture test proving detail and search URLs are refused.
  - A live smoke run of each job board for 1 role and 1 page completes within the rate limits.
  - 20 sample startup names resolve to the correct domains ≥ 85 % (manually checked list in fixtures), with the Clearbit-only hit rate reported separately.

### Phase 3 — Openings
- Careers page finder, ATS detection, Greenhouse/Lever/Ashby/Workable clients, generic HTML extractor, role matching.
- **Accept when:** ATS detection test over ≥ 15 real careers-page fixtures (incl. at least 3 Keka/Zoho/Darwinbox examples); live smoke test fetches jobs from one real board per ATS type; role-match returns schema-valid output.

### Phase 4 — Classify + score
- **Accept when:** on a hand-labelled set of 30 companies (I'll label), India detection ≥ 90 % accurate and company type ≥ 80 %.

### Phase 5 — People
- **Accept when:** on 15 hand-checked companies, ≥ 70 % have at least one correct target person with a valid `source_url`; zero LinkedIn URLs fetched (assert on `fetch_log`); zero search queries containing `linkedin` (assert on `ledger`); no `people.source_url` on linkedin.com.

### Phase 6 — Patterns + verification
- **Accept when:** pattern inference unit tests (multiple templates, conflicting evidence, shape-only fallback); name-normalisation tests on ≥ 20 Indian name shapes; email-extraction tests (mailto, obfuscated, asset-TLD false positives); `classify_reply` table-driven tests for every row in §8; catch-all domains never produce `ready`; per-MX rate limits proven with a fake SMTP server in tests (`aiosmtpd`).

### Phase 7 — Score, dedupe, export
- **Accept when:** dedupe test against a sample of my existing contacts; suppression respected; CSV matches the column spec; sender adapter round-trip test (after I provide details).

### Phase 8 — UI (`enricher ui` → http://localhost:8775; 8765 belongs to the tracker)
Pages:
1. **Profile** — role chips, keyword include/exclude chips, drag-and-drop ordering of company types and contact targets (SortableJS), save as preset, load preset.
2. **Run** — start / pause / resume all or per stage; concurrency sliders.
3. **Live** — counts per stage (queued/running/done/failed/dead), throughput last hour, recent errors.
4. **Review** — `ready` and `parked` tables with evidence links; buttons: suppress, re-verify, export.
5. **Budget** — OpenAI $, Brave queries, Hunter credits vs caps; link to LangSmith project.
- **Accept when:** editing profile in UI updates `profile.yaml`; pause stops claiming new jobs within 5 s.

### Phase 9 — Always-on operation (Windows)
- `scripts/run.sh` (inside WSL) starts `enricher run` with log rotation (`logs/enricher.log`, 10 MB × 5).
- Windows Task Scheduler task: at log-on and daily, action `wsl.exe -d Ubuntu -- bash -lc "cd ~/enricher && ./scripts/run.sh"`, "restart on failure".
- Document in `docs/ops.md`: set Windows power plan "Sleep: Never" when plugged in; how to check status; how to stop.
- Graceful shutdown on SIGTERM: stop claiming, finish/release running jobs.
- **Accept when:** killing the process mid-run and restarting loses no jobs and duplicates no contacts.

### Phase 10 — Feedback loop
- **Accept when:** a simulated hard bounce marks the contact invalid, adds suppression, lowers pattern confidence, and (at 2 bounces) flips the domain to unreliable and parks its remaining ready contacts.

---

## 13. Settings defaults (`config/settings.yaml`)

```yaml
concurrency:
  discover: 4
  resolve_domain: 8
  openings: 8
  classify: 6          # bounded by OpenAI rate limits
  people: 6
  patterns: 8
  verify: 3            # plus per-MX limit below
  export: 1
fetch:
  per_host_interval_s: 3
  per_host_max_concurrent: 2
  timeout_s: 15
  max_body_mb: 3
  render_max_concurrent: 2
jobboards:
  enabled: [internshala, naukri]
  run_every_hours: 24
  per_request_interval_s: 6
  max_pages_per_role: 3
  max_requests_per_day: 150
  pause_on_block_hours: 24
resolve:
  clearbit_enabled: true
  clearbit_min_name_score: 90
smtp:
  mode: smtp            # set by Phase 0: smtp | no_smtp
  helo_name: "<set me>"
  mail_from: "<set me>"
  max_probes_per_hour: 120
  max_probes_per_domain_per_hour: 10
  max_candidates_per_person: 3
  greylist_retry_min: 15
budgets:
  openai_monthly_usd: 4.00
  brave_monthly_queries: 1000   # verify against Brave's current free credit
  hunter_monthly_credits: 50
llm:
  default_model: gpt-5-nano
  escalation_model: gpt-5-mini
  max_input_tokens: 3000
  use_batch_api: false
  prices_per_1m:                # verify in Phase 1
    gpt-5-nano: {input: 0.05, output: 0.40}
    gpt-5-mini: {input: 0.25, output: 2.00}
scoring:
  min_company_score: 0.45
  reverify_days: 30
  allow_catchall_with_strong_pattern: false
  guess_generic_hiring_addresses: false
recrawl:
  openings_days: 7
  funding_news_days: 7
```

---

## 14. Known limits (so nobody is surprised)

- **Yield is bounded by search credits and verification, not CPU.** Measure real yield after the first week before tuning.
- **Catch-all domains can't be verified.** Their contacts stay `parked` by design.
- **If port 25 is blocked**, `ready` comes only from published addresses and Hunter credits.
- Indian careers pages on Keka/Zoho/Darwinbox have no public API; HTML extraction will need maintenance when layouts change.
- I'm sending from a personal account: keep daily send volume low in the sender, and keep `max_contacts_per_company` at 2.
- **Job boards:** Internshala's and Naukri's terms of use prohibit automated access even to public pages. Logged-out, low-rate, robots-respecting reads for a personal job search are low risk, but not zero: the realistic consequence is an IP block, and the pipeline then pauses that board. Naukri may stop working at any time (it's JS-rendered and bot-protected).
- Clearbit Autocomplete is an unofficial free endpoint (HubSpot owns Clearbit). It may disappear, so domain resolution must still work with it switched off.

## 15. Open inputs from me
- [x] Port 25 test: `enricher preflight` does it against Google, Microsoft and Zoho MX hosts and writes `smtp.mode` (result in `docs/enricher/decisions.md`)
- [ ] Calibration emails (≈20 real, ≈10 fake) → `data/enricher/calibration.csv` (`email,expected`), then `enricher preflight` again
- [x] Company DB export + column names (`sheets/Company_DB.csv`: Name, Company, Email, Status — auto-mapped)
- [x] Resume PDF (`resume.pdf` in the repo root; `enricher profile build`)
- [x] Sender DB: `data/outreach.db` (tracker, SQLite) — `contacts.status`, `messages.direction/bounce_kind/bounce_final` (read from `tracker/db.py`)
- [ ] API keys in `.env`: OpenAI, LangSmith, Brave, Hunter (optional)
- [ ] Role slugs to search on Internshala/Naukri (e.g. `python-django`, `machine-learning`, `backend-development`). No board login credentials are needed or stored.

---

## 16. Reused code from other projects (both MIT; attribute in `docs/third_party.md`)

Reviewed on 2026-12-11: `github.com/neill-dev/arachnode` (MIT, © 2026 Vaibhav Sharma) and `github.com/dhruvmojila/coldreach` (MIT, © 2024 Dhruv Mojila). We **port** small, self-contained pieces into our own modules. Each ported file keeps a header comment naming the source file and license. We don't vendor either repo whole: both are built on architectures we chose not to use (§0.6).

| We take | From | Into | Changes we make |
|---|---|---|---|
| Internshala listing parser, selector fallbacks, pagination stop-on-redirect | arachnode `scraper-service/scrapers/internshala.py` | `sources/jobboards/internshala.py` | Use our fetcher (robots, rate limit, honest UA); `selectolax` instead of BeautifulSoup |
| Relative-date parser ("3 days ago") | arachnode `internshala.py` | `sources/jobboards/relative_dates.py` | Return dates in IST |
| Naukri selector map | arachnode `scrapers/naukri.py` | `sources/jobboards/naukri.py` | Render with Playwright (their httpx version gets an empty shell); no `jobapi` calls |
| ATS detection additions (`grnh.se`, Workday) and the `PlatformScraper` shape | arachnode `crawler/parsers/ats_detector.py`, `scrapers/base.py` | `ats/detect.py`, `sources/jobboards/base.py` | Keep our documented Ashby endpoint, not arachnode's private GraphQL |
| Clearbit Autocomplete domain lookup, noise-domain list | coldreach `resolve/company.py` (also arachnode `discovery.py`) | `resolve/clearbit.py` | Results are candidates only; homepage name-check still required |
| Email extraction (mailto, regex, obfuscation, asset-TLD and escape filters), contact-page path list | coldreach `sources/web_crawler.py` | `extract/emails.py`, `stages/s6_patterns.py` | Keep TLS verification on; go through our fetcher |
| Name parsing + 12-format generator + shape-based `most_likely_format` + companion formats | coldreach `generate/patterns.py`, `generate/learner.py` | `extract/names.py`, `stages/s6_patterns.py` | Indian honorifics and initials; name-aware inference comes first |
| MX lookup with A-record fallback | coldreach `verify/dns_check.py` | `verify/mx.py` | A-only → `unknown`, not pass |
| Syntax + disposable-domain gates and blocklist file | coldreach `verify/syntax.py`, `verify/disposable.py`, `data/disposable_domains.txt` | `verify/syntax.py`, `verify/disposable.py` | — |
| Random-address catch-all probe idea | coldreach `verify/catchall.py` | `verify/catchall.py` | Probe directly over SMTP, not via Reacher |

**Deliberately not taken:**
- LinkedIn scrapers and public-directory lookups (both repos). LinkedIn is banned outright.
- GitHub commit-email and org-member mining (both). Against GitHub's acceptable use policy.
- User-agent rotation and fake browser UAs (arachnode `middlewares.py` and scrapers). That's evasion, which §0.4 forbids.
- arachnode's microservices + Redis + Postgres + Ollama stack. Against §0.6, and no local LLMs.
- arachnode's SMTP verifier (no catch-all test, fake sender).
- coldreach's Holehe (third-party account enumeration), SpiderFoot/theHarvester (Docker OSINT suites, too broad), WHOIS (Indian/.in WHOIS is almost always redacted), Reddit and DuckDuckGo-HTML scraping, and Groq query generation (we use OpenAI).
- Wellfound and Glassdoor spiders (arachnode). On our deny-list.