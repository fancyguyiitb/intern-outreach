# Decisions (what differs from PLAN.md and why)

Dated 2026-12-11 unless noted.

1. **Native Windows Python, not WSL2.** The existing tools (radar, emailer, tracker) all run on native
   Windows Python; the enricher does the same so the later merge is trivial. Nothing in the plan needs
   Linux (Playwright, DNS, SMTP all work on Windows). Port 25 behaves identically either way.
2. **Own venv at `.\.venv`**, separate from `..\.venv` used by the running tracker, so installing the
   enricher's dependencies cannot change the tracker's. `enricher.bat` picks it up automatically.
3. **UI port 8775** (plan said 8765, which the tracker owns).
4. **Default models `gpt-5.4-nano` / `gpt-5.4-mini`.** `gpt-5-nano`/`gpt-5-mini` still exist on the API but
   are not on the pricing page any more, so their cost cannot be verified; the budget cap needs verified prices.
   Both remain selectable in `settings.local.yaml`; the unverified ones are charged at the 5.4 prices to stay conservative.
5. **Seed companies are evidence, not pipeline input, by default** (`sources.seed_enqueue: false`). The seed
   sheet is my already-contacted list: its 2,339 known work emails give instant email-pattern evidence per
   domain, but re-enriching 2,400 already-contacted companies would spend most of the LLM budget on the
   least useful targets. Flip the setting to enrich them too.
6. **Seed emails are never re-verified or re-exported.** The plan said to import them as `candidate`
   contacts; that would mean ~2,300 SMTP probes for addresses the sender already has (and would dedupe away).
7. **Job boards are read logged-out only**, never with the new Internshala/Naukri accounts. Accounts are
   for applying by hand. Naukri is rendered with Playwright because plain HTTP gets an empty shell;
   its private `jobapi` is never called.
8. **Own robots.txt parser.** `urllib.robotparser` drops Internshala's `User-Agent: *` group (blank line
   after the agent line) and ignores `*`/`$`. `net/robots.py` implements RFC 9309 matching instead.
9. **Workable via HTML.** The widget API returns empty job lists for every account tried; the HTML
   extractor handles Workable pages like any other careers page.
10. **Generic inboxes (`careers@`…) go to `connections.csv` only**, not to `connections_ready.csv`:
    the emailer's template addresses a named person.
11. **HELO identity = this machine's host name** (configurable). Docker Desktop makes `getfqdn()` return
    `host.docker.internal`, which is skipped. `MAIL FROM` = `GMAIL_ADDRESS`, an address I own; the probe
    refuses to run without one.
12. **A `250` on a domain whose catch-all test was inconclusive is `parked`, not `ready`** (for guesses).
    Only a `250` on a domain that rejected the random address counts as proof.
13. **Workers/day caps for boards are counted from `fetch_log`**, so a restart cannot reset them.
14. **HN emails** are kept only if they are work addresses (free-mail is dropped) and are marked
    `published` with the comment URL as source.

15. **Naukri is off in practice.** Its CDN returns 403 for our `robots.txt` request, which we treat as "all
    disallowed"; we do not change headers or fingerprints to get through. The adapter stays and re-checks daily.
16. **Name check must cover the whole core name.** First-word TLD guesses produced hope.com / women.com /
    groot.com for foundations; `resolve.domain.name_score` now demands the core name in the title/site/h1.
17. **Companies named like NGOs/colleges/staffing agencies are skipped at discovery**
    (`profile.company_name_exclude`), saving LLM budget for actual employers.
18. **India-only source override applies only when the model is unsure** (confidence < 0.7): a confident
    "not Indian" almost always means the domain resolved to the wrong company.


## v2 (2026-12-12): sheet-first, parallel agents, proof ladder

19. **`Company_contacts.csv` is the main input** (read-only; all its companies are wanted: no India check, no score
    cut-off). A sheet email counts as evidence only if its username matches the person's name under a template
    (one-letter typos tolerated); the company domain is the majority of those (2+ votes trusted, 1 vote = hint that
    must pass the homepage check). Personal free-mail is never evidence and never exported; the LinkedIn column is ignored.
20. **Verification without any external API.** Port 25 is blocked on the home network, so proof comes from a ladder:
    L1 published, L2 delivered by my tracker without a bounce, L3 domain format proven by >= 3 agreeing named
    examples (tracker deliveries count double; any bounce in the format without a delivery kills the proof),
    L4 SMTP. Only L1-L4 reach `sheets/Enriched_Contacts.csv`. `smtp.mode: auto` re-checks port 25 every 3 h and,
    when it opens (other network / hotspot), re-verifies L3/L5/L6 contacts by SMTP automatically.
21. **Canary per domain.** Until an address in a domain's format has been delivered, only one L3 contact there is
    `null` (sendable) in the sheet; the rest are `wait_canary` (the emailer never sends a non-null status). The
    tracker's delivery data flips them to `null` after 72 h without a bounce, or to `withdrawn` on a bounce.
22. **Verified sheet = emailer format only.** The emailer rewrites any sheet whose header is not exactly
    Name,Company,Email,Status, so proof details live in `data/enricher/connections.csv`.
23. **One OS process per agent** (6 source agents, 7 stage agents, housekeeping), supervised and restarted on a crash
    or a missing heartbeat. Per-site politeness is shared through a `host_slots` table so two agents never hit the
    same site faster than the limit. On Windows the venv's python.exe is a launcher: the supervisor kills the whole
    process tree (`taskkill /T`) and releases jobs by the real pid each agent records.
24. **SQLite statements are single hops** (`db.py`): with several workers per connection, a half-read SELECT plus a
    write from another worker made SQLite fail instantly with "database is locked" once another process had
    committed (reproduced: ~88% of operations failed under 6 processes x 8 workers; 0 after the fix).
25. **Search without a key: DuckDuckGo's HTML endpoint** (`html.duckduckgo.com`, robots allows all), 1 query / 8 s,
    250 / day, paused 12 h on any block. LinkedIn and people-data brokers (theorg, theofficialboard, signalhire, ...)
    are dropped before parsing. No headless browser is used for search engines (Google/Bing forbid it and answer
    with CAPTCHAs, which would need evasion).
26. **People per company: up to 25**, all target buckets including HR/TA. Rules first (schema.org Person, name/title
    blocks), the LLM only when rules find < 2 people on a page.
27. **No re-contact:** a person my tracker already emailed (any address) is not exported again with a new address.
28. **OpenAI budget $50/month** (daily soft cap ~$2.42; was $20 until 2026-12-12).
29. **A sheet domain is trusted only if it looks like the company's own** (name or acronym match, `resolve.domain.domain_relates`)
    **or 3+ different people agree on it.** Live data showed the listed people's *previous* employers winning the vote
    (Providence India -> deloitte.com, Novo Nordisk -> lilly.com, Atlassian -> netapp.com); those are now hints that must
    pass the homepage check.
30. **Companies have an email domain separate from the website** (`companies.email_domain`): MakeMyTrip staff use
    go-mmt.com, CarDekho staff girnarsoft.co.in. Formats and generated addresses use the email domain.
31. **Names and roles are filtered before people are stored:** headings extracted as names ("Digital Health Executive") are
    rejected; media / marketing / sales / finance / legal / board titles never become targets even if the LLM says otherwise.
32. **Search is rationed:** DuckDuckGo allows ~250 queries/day at 1 per 8 s, shared by all agents. Domain resolution gets 80/day;
    the people agent searches only for companies whose own site gave fewer than 5 people, 2 queries each.
34. **Web search is its own agent (`people_search`, 1 worker).** Waiting for the shared 8-second search slot inside the
    people agent stalled its site scraping (26 companies / 9 min -> 58 / 10 min after the split). DuckDuckGo's HTML page
    returns *no results* for several quoted phrases joined with OR, so queries are plain ("<company> leadership team",
    "<company> head of engineering"); hits on the company's own domain are read like team pages. Free search yields a
    few extra leaders per company at best: most hits are LinkedIn pages, which are dropped.
35. **Titles that belong elsewhere are rejected** (`extract.names.title_elsewhere`): investors, board members and other
    companies' executives listed on team pages ("Salesforce CEO", "CEO of Zerodha", "ex-CEO", "Managing Director, <fund>").
36. **More search without scraping Google** (2026-12-12). DuckDuckGo cap raised to 500/day at 1 query per 6 s (our own
    limit; timeouts widen the interval, a block pauses 12 h). Brave Search API as a fallback only when DuckDuckGo is out or
    found nothing, people stage only, max 30/day and 900/month, inside Brave's $5 monthly free credit ($5 per 1,000 requests,
    plans page checked 2026-12-12; a card is required to subscribe). Common Crawl's URL index adds team/leadership pages
    without spending searches, but measured coverage of these companies is thin and its server often answers 502/504, so it
    is one bounded attempt (25 s) per domain, retried after 3 days.
    Not done: scraping Google with CAPTCHA solving. Google's robots.txt disallows /search for all bots and solving its
    CAPTCHAs is circumventing an anti-bot control (PLAN §0.4). Google's official Custom Search JSON API is closed to new
    customers and is discontinued on 2027-01-01 (developers.google.com, checked 2026-12-12).
37. **Port 25 is blocked by the carrier, not the laptop** (2026-12-12, on the mobile hotspot): the same test host answered on
    587, 2525 and 443 but not 25; no outbound firewall rule; only Windows Defender installed. SMTP proof therefore needs a
    machine on a network that allows outbound 25 (a VPS); `smtp.mode: auto` starts probing by itself wherever 25 works.
38. **People-data aggregators are never a source** (cbinsights, comparably, affluense, owler, crunchbase, ... in the
    deny-list), a company name plus a role word is not a person ("Galytix CEO"), and a comma part naming another
    organisation rejects the title (", Chief People Officer, Crunchbase") unless it is a role or an internal unit
    ("Chief People & Places Officer", "QuickBooks Team"). `enricher revalidate` re-applies the rules to people already
    found (first run: 14 of 104 removed, mostly investors, customers on testimonial pages and aggregator sources).
39. **One app** (2026-12-12). The tracker's server + Next.js UI is the single app (`start.bat`, port 8765); the finder
    has three pages in it and is controlled through `/api/enricher/*` (`tracker/enricher_bridge.py`). The tracker never
    imports the finder's async code: it reads `data/enricher/enricher.db`, writes only control rows (pause, shutdown,
    queued jobs, suppress / re-check), edits profile + settings.local.yaml, and starts `python -m enricher run` detached
    (keeps running when the app closes). One shared `.venv` for every tool. The finder's own FastAPI UI (`enricher ui`)
    still exists but is no longer the documented way in.
40. **The verified sheet is one of the tracker's sheets** (`Enriched_Contacts`, added when the file exists). The tracker
    imports it like the others; the finder therefore skips sender-dedupe for its own exported rows (otherwise it would
    see them "already in the sender" and withdraw them). `wait_canary` / `withdrawn` rows are never sent (not `null`).
41. **A second copy of the server never sends**: `TRACKER_NO_BACKGROUND=1` turns off Gmail auto-sync and the batch
    scheduler (used for testing next to a running app).
42. **AI failover chain** (2026-12-13). The plan said "no local LLMs"; that is reversed for resilience. Every LLM call
    goes through `llm.providers` in order: OpenAI (paid, budget-capped) then Ollama on this laptop (free, qwen2.5:3b,
    2.1 GB of the RTX 3050's 4 GB). Timeouts/5xx mark a provider down for 5 min, out-of-credit / rejected key /
    provider rate-limit for 6 h, our own $ cap for 1 h; the state is shared through `meta` so every agent skips it.
    Any OpenAI-compatible free tier (Groq, Gemini, OpenRouter, ...) can be added with a key; `llm.routes` sends a
    task to a different chain (e.g. cheap high-volume tasks to the free model first). Live check: classify 6.1 s,
    people 2.6 s, opening match 2.4 s, all schema-valid; weaker judgment than OpenAI (it skipped one opening and
    misread "remote"), so it stays the fallback. Tests pin the chain to OpenAI so they never call a real model.
43. **Email quality on the dashboard** (`tracker/quality.py`, `/api/quality`, "Are the emails real?"). Every sent
    address is one of: real (delivered or replied), didn't exist (not found / unreachable), blocked (company filter:
    says nothing about the address), other bounce, waiting (first email < 3 days old, or sent by the app and not yet
    seen by the Gmail sync), unknown. Accuracy = real / (real + didn't exist); the FIRST email decides (a recent
    follow-up does not reset the clock). Per sheet, per week of first send, worst domains, and for the finder's
    sheet per proof level (L3 split into 1-2 vs 3+ examples) and per address origin, so the proof bar can be tuned
    from real outcomes. First numbers: Company_DB 82.3% accurate, 75.3% delivered (892 settled).
    The finder's hold markers (wait_canary, withdrawn) no longer count as "sent" in the tracker's delivery states.
33. **HTTP/1.1 only.** httpx's HTTP/2 client raised `ProtocolError: SEND_SETTINGS in state CLOSED` under concurrent use.

## Preflight 2026-12-11T10:22:50+00:00

- Verification mode chosen: **no_smtp**
- Port 25: google: closed; microsoft: closed; zoho: closed
- Calibration: 0/0 real addresses confirmed on non-catch-all domains, 0 real on catch-all domains, 0/0 fakes wrongly marked valid.
- Results: {}; providers: {}
- Note: Port 25 is blocked from this network: only published and Hunter-verified addresses can become ready.
- Note: No calibration list at C:\Users\techn\Downloads\Intern Shit\projects\dev\intern-outreach\data\enricher\calibration.csv (columns: email,expected). Skipped accuracy check.

## Preflight 2026-12-12T16:32:23+00:00

- Verification mode chosen: **no_smtp**
- Port 25: google: closed; microsoft: closed; zoho: closed
- Calibration: 0/0 real addresses confirmed on non-catch-all domains, 0 real on catch-all domains, 0/0 fakes wrongly marked valid.
- Results: {}; providers: {}
- Note: Port 25 is blocked from this network: only published and Hunter-verified addresses can become ready.
- Note: No calibration list at C:\Users\techn\Downloads\Intern Shit\projects\dev\intern-outreach\data\enricher\calibration.csv (columns: email,expected). Skipped accuracy check.
