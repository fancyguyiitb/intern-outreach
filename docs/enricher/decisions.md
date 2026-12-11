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

## Preflight 2026-12-11T10:22:50+00:00

- Verification mode chosen: **no_smtp**
- Port 25: google: closed; microsoft: closed; zoho: closed
- Calibration: 0/0 real addresses confirmed on non-catch-all domains, 0 real on catch-all domains, 0/0 fakes wrongly marked valid.
- Results: {}; providers: {}
- Note: Port 25 is blocked from this network: only published and Hunter-verified addresses can become ready.
- Note: No calibration list at C:\Users\techn\Downloads\Intern Shit\projects\dev\intern-outreach\data\enricher\calibration.csv (columns: email,expected). Skipped accuracy check.
