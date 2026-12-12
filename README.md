# intern-outreach

## Start here

```powershell
copy .env.example .env      # once: Gmail address + app password, OpenAI key
.\start.bat                 # first run sets up .venv + the UI, then opens http://127.0.0.1:8765
```

One app, controlled from the browser:

| Sidebar | What it does |
|---|---|
| **Outreach** → Dashboard, Needs reply, All replies, Contacts | Gmail replies, AI triage, every contact's status |
| **Outreach** → Send emails, Scheduled | campaigns and scheduled batches from any sheet, incl. **Enriched_Contacts** |
| **Contact finder** → Find contacts | start / stop / pause the finder, its 15 agents, queues, sources, budget, one-click actions |
| **Contact finder** → Found contacts | verified contacts with their proof (L1–L4), parked ones, suppress / re-check |
| **Contact finder** → Finder settings | roles, keywords, who to contact, budgets, search limits, workers per stage |

Closing the `start.bat` window stops the app; the finder keeps running in the background until you press
**Stop** on *Find contacts* (or tick "start automatically" in Finder settings). `start.bat dev` gives a
hot-reloading UI for editing `tracker/web`; `start.bat setup` reinstalls everything.

One repo for the whole internship outreach loop:

1. **radar** finds recently funded small/mid US and EU startups, the people who work there, their
   emails and their open internships. Everything lands in a local SQLite DB that grows each run.
2. **emailer** sends personalised emails (resume attached) from Gmail and tracks a `Status` per row.
3. **applier** opens each internship posting in a visible browser, fills the whole form (details,
   resume upload, screening questions, essays), lets you review, submits, and learns your answers.

```
radar run  ->  data/radar.db  ->  radar export  ->  sheets/Startup_Contacts.csv     ->  emailer
                                               ->  sheets/Intern_Applications.csv  ->  applier
```

## Layout

```
radar/                 crawler package (python -m radar ...)
emailer/               email_sender.py + templates/
applier/               form filler (python -m applier ...)
tracker/               the app's server: Gmail replies, AI triage, sending, dashboard + the finder's controls
tracker/web/           the app's Next.js UI (static build served by tracker)
enricher/              contact finder: Indian companies -> right people -> proven emails (python -m enricher)
sheets/                Company_DB.csv           your original contact list (emailer default)
                       Startup_Contacts.csv     contacts found by radar, same 4-column format
                       Intern_Applications.csv  internship postings and leads with links
data/radar.db          crawl database
data/outreach.db       tracker database (messages, replies, analysis, drafts)
data/enricher/         finder database, connections.csv, profile, settings
sheets/Enriched_Contacts.csv  verified contacts from the finder (emailer format)
crawl.bat              continuous mode: keeps crawling until Ctrl+C
run_daily.bat          one batch: radar run + export
apply.bat              python -m applier apply (arguments pass through)
email.bat              the emailer on its own (arguments pass through)
start.bat              THE entry point: sets up, builds and opens the app (finder controlled in the UI)
tracker.bat            the same server from the terminal (sync / import commands)
enricher.bat           the finder from the terminal (run / stop / preflight / status ...)
autopilot.bat          crawler window + applier in watch mode
```

`sheets/`, `data/`, `resume.pdf` and `.env` are git-ignored: they hold personal data.

## Setup

`start.bat` does it the first time (or `start.bat setup`): one virtual environment `.venv` with
`requirements.txt` + `enricher/requirements.txt`, Chromium for Playwright, and the UI's Node packages.
Every `.bat` uses that `.venv`.

## Crawling

Two ways to run the crawler. Both fill the same DB and the same two sheets.

```powershell
.\crawl.bat                  # continuous: runs until Ctrl+C (or: python -m radar crawl)
.\crawl.bat --hours 3        # stop by itself after 3 hours
.\run_daily.bat              # one batch of up to 400 companies, then exit
```

Continuous mode runs three things at once:
- **Discovery** re-pulls every source each hour (`CRAWL_DISCOVER_EVERY_MIN`) and saves each source's companies as soon as it finishes.
- **128 enrichment workers** (`WORKERS`) crawl company sites from a queue: new companies first, then any not crawled for 14 days. HTML parsing runs in a pool of processes (one per CPU core minus two), so it never bottlenecks the network workers.
- **Export** merges new rows into both sheets every 15 minutes (`CRAWL_EXPORT_EVERY_MIN`) and again when you stop.

A progress line prints every minute. When everything known is fresh it idles until the next discovery round.

## Emailing

```powershell
python emailer\email_sender.py --startups       # email the radar contacts
python emailer\email_sender.py                  # email your original Company_DB.csv
python emailer\email_sender.py --csv path.csv   # any other sheet
python emailer\email_sender.py --startups preview 0
```

The emailer asks for a row range and a mode (`send`, `followup`, `preview`). It only sends `send`
to rows with Status `null` and `followup` to rows with Status `email_sent`, then writes the new
Status back. Keep `TEST_MODE` / `DRY_RUN` on until a preview looks right.

`email.bat` runs the same emailer on its own (`email.bat --startups`, `email.bat preview 0` ...).
Rows whose Status is anything but `null` / `email_sent` (replied, interested, dead_end, bounced ...)
are never emailed again, and a run only writes back the rows it sent, so statuses changed meanwhile
in the tracker are kept.

## Tracker (local web UI)

```powershell
.\start.bat              # one command: API + UI in two terminal windows, opens http://localhost:3000
.\tracker.bat            # or: single process, builds the UI once (needs Node.js), opens http://127.0.0.1:8765
.\tracker.bat sync       # Gmail sync + reply analysis in the terminal, no UI
.\tracker.bat rebuild    # after editing tracker\web
```

Everything runs on this computer: a Python server bound to 127.0.0.1 and a Next.js UI built to
static files. The page updates live (Server-Sent Events): a sync, a campaign or a status change shows
up in every open tab at once. Nothing new to set up: it uses `GMAIL_ADDRESS` / `GMAIL_APP_PASSWORD`
(Gmail over IMAP, read-only, nothing is marked read) and `OPENAI_API_KEY` from `.env`.

- **Sync Gmail** (button, and every 30 min while open) reads sent mail, replies and bounce notices
  for every address in the sheets. A colleague answering in the same thread counts as a reply.
- **What happened to each email**: delivered, replied, address doesn't exist, blocked by the
  company's firewall / mail filter, server unreachable, inbox full, delayed. Each bounce shows the
  server's own answer. Any final bounce or block marks the contact `bounced`.
- **AI reply analysis** (OpenAI) per reply: category (interested, interview, referral, question, not
  hiring, rejection, asked to stop, auto reply, bounce), sentiment, a one-line summary, the next
  step, a draft reply, and any address they redirected you to (one click adds it to the sheet).
  Clear no's, "left the company" and "please stop" become `dead_end`.
- **Needs reply** inbox: edit the draft and send it in the same Gmail thread (dry run / test / live).
- **Contacts**: search and filter by status, delivery outcome, sheet; bulk-mark; "Gone cold" (no
  reply 14 days after the follow-up) can be marked dead ends in one click.
- **Send emails**: the emailer's first email / follow-up for the next N eligible rows of a sheet,
  with preview, dry run and test modes and a live log.
- **Dashboard**: reply rate, funnel, delivery outcomes, weekly sent / replies, reply types.
- **Email styles (A/B)**: pick a writing style or "Mix" on Send emails. Each email and subject is
  rewritten by OpenAI from your template + `resume.pdf` (no invented facts; your signature and resume
  link are added unchanged). Mix rotates styles evenly, a contact keeps its style for the follow-up, and
  the dashboard compares reply rates per style. `original` (template as-is) is the control group.
  Edit or add styles in `emailer/styles.json`; every sent email's exact text is kept per contact.
- **Scheduled**: write a whole batch now, send it later. Pick the rows, style and mode, a start date and
  time, and a window to spread it over (default about one email a minute). The AI writes every draft
  right away, 4 at a time, and you can read, edit, rewrite or remove any of them before they go. At the
  start time the emails send themselves, each at a random moment in its own slot and never closer than
  20 s (`TRACKER_MIN_GAP_SEC`), so Gmail never sees a burst. Contacts in a batch are held back from
  other campaigns, and each contact's status is checked again just before sending, so anyone who
  replied or bounced in the meantime is skipped. You can pause, resume, reschedule, "send now" or cancel
  a batch at any time. The tracker has to be running at send time. While a batch waits, Windows is kept
  from idle sleep (closing the lid or shutting down still stops it). If the PC was off, the batch
  carries on when the tracker starts again, re-spaced from that moment. Gmail's daily limit pauses the
  batch until you resume it.

Status changes (yours or automatic) are written straight into the sheet's `Status` column, and the
first write of each day keeps a copy in `data/backups/`. A status you set by hand is never changed
automatically. If a sheet is open in Excel, the change waits and is retried. Statuses:
`null`, `email_sent`, `followup_sent`, `replied`, `interested`, `interviewing`, `offer`, `dead_end`, `bounced`.

OpenAI cost: with `LANGSMITH_API_KEY` in `.env`, every OpenAI call (email writing, reply analysis,
the applier) is traced to the LangSmith project `intern-outreach` with model, tokens and cost, grouped
under `write_email` (tagged with the style) and `analyze_reply`. Prompt and reply text are not sent to
LangSmith unless `LANGSMITH_LOG_CONTENT=true`. A gpt-5-mini email costs about $0.004.

Long runs stay responsive: emails are written at most 6 ahead of sending, a dropped Gmail connection is
reopened, the run stops by itself on Gmail's daily sending limit or 5 failures in a row, and the
UI fetches only new log lines.

Settings (`.env`, all optional): `TRACKER_SYNC_DAYS` (400, how far back the first sync reads),
`TRACKER_COLD_DAYS` (14), `TRACKER_FOLLOWUP_AFTER_DAYS` (5), `TRACKER_AUTO_SYNC_MIN` (30, 0 = off),
`TRACKER_PORT` (8765), `TRACKER_SHEETS` (`Company_DB=sheets/Company_DB.csv,Startup_Contacts=...`).
Data lives in `data/outreach.db`. To work on the UI with hot reload, keep the tracker running and run
`npm run dev` in `tracker/web` (http://localhost:3000).

## The two sheets

Both are **merged, never overwritten**. Existing rows keep their position and whatever you typed in
Status/Notes; each export only appends new rows. Close the file in Excel before exporting, or the
export writes `*_new.csv` instead.

**Startup_Contacts.csv** has `Name,Company,Email,Status`, exactly what the emailer expects.
- Only emails seen on a page or derived from a pattern the company provably uses (`--min-confidence guess` adds unverified guesses, which bounce more).
- Up to 3 people per company, founders and senior people first, plus one hiring mailbox (`jobs@`, `careers@`, `hello@`, `founders@` ...). Hiring mailboxes get Name `Team` so the template reads "Dear Team".
- Emails already in `Company_DB.csv` are skipped, so nobody is emailed twice.

**Intern_Applications.csv** has one row per internship.
- `Type=Posting` is a live intern / new-grad job from the company's Greenhouse, Lever, Ashby, Workable or Recruitee board, with a direct apply link.
- `Type=Lead` is a company whose site or HN hiring post mentions internships, linked to its careers page.
- Each row also has region, funding, team size, about, the best contact (name, title, email + confidence, LinkedIn), the hiring mailbox, and first/last seen dates. `Status` and `Notes` are yours.

## Radar commands

```powershell
python -m radar crawl [--hours N] [--workers N] [--sources ...] [--stale-days N]
python -m radar run [--sources yc,hn,launchhn,news,portfolio,sec] [--limit N] [--workers N]
python -m radar discover          # only pull new companies
python -m radar enrich --limit N  # only crawl sites
python -m radar export [--min-confidence found|pattern|guess]
python -m radar stats
python -m radar show <company>    # everything known about one company
```

## Radar sources

| Source | Gives |
|---|---|
| Y Combinator public API (yc-oss mirror) | last 10 batches (`YC_BATCHES`) with team size, site, location |
| Hacker News "Who is hiring?" | last 6 months (`HN_MONTHS`), often with direct emails and intern mentions |
| Launch HN | YC companies announcing themselves on HN in the last year |
| Investor portfolios (`portfolio`) | starts from 15 seed-stage fund pages (Kima, Antler, Seedcamp, Techstars ...). Every fund a startup's site links to ("backed by") or that appears on another portfolio joins a frontier, so this source keeps growing the longer the crawler runs |
| Funding news RSS | TechCrunch, Crunchbase News, EU-Startups, Tech.eu, Sifted, Silicon Canals, UKTN and more, paged back 5 pages (`FEED_PAGES`), plus about 60 Google News queries per round, seed / pre-seed / Series A across US and EU cities |
| SEC EDGAR Form D | US private raises and officer names. Off until `SEC_USER_AGENT` is set |
| Remote internships (`remote`) | dedicated to remote roles, refreshed every 6 h (`REMOTE_REFRESH_HOURS`): the SimplifyJobs internship list (remote, tech, no US-citizens-only roles) and the Himalayas remote job board API (internships open to anyone or to `REMOTE_HOME_COUNTRY`, default India). Himalayas pages are behind a bot check, so each role is matched to the same role on the company's own Greenhouse / Lever / Ashby board; unmatched ones keep the Himalayas link for applying by hand |

Size guard: a company with more than `MAX_OPEN_JOBS` (60) open roles on its job board is marked
`too_big` and left out of both sheets, except for its remote internships.

Tech only: the internship sheet keeps software, ML/AI, data, electrical, embedded, hardware,
robotics, quant and similar roles, and drops sales, marketing, GTM, finance, ops, legal, design,
mechanical and lab-science ones (`radar/roles.py`). Rows you already marked are never dropped. The
`Remote` column says who a remote role is open to: `Remote (anywhere)`, `Remote (India)`, `Remote (US)` ...

Per company it crawls only the company's own site (robots.txt respected, 1 req/s per domain):
team/about/careers pages, JSON-LD, mailto links, GitHub org public members, ATS job boards. Emails
get a confidence: `found` (on a page), `pattern` (company's own format), `guess` (MX exists, common
format). Advisors, investors and testimonial quotes are tagged as mentions and never emailed.

## Applying

```powershell
python -m playwright install chromium     # once
# put OPENAI_API_KEY=... in .env (essays and open questions; optional but recommended)
python -m applier setup                   # once: confirm profile from resume.pdf + one-time questions
python -m applier apply --limit 5         # or .\apply.bat --limit 5
```

It takes `Posting` rows from `sheets/Intern_Applications.csv` that have an empty `Status` and sit on
Ashby, Greenhouse, Lever or Workable. For each one a Chromium window opens the posting, then:

1. reads the job description, opens the application form, uploads `resume.pdf`
2. fills every field: your details from the profile, screening questions from memory, the rest
   (essays, "why us", odd questions) in one OpenAI call grounded in your resume and the job description.
   It never invents facts: a personal fact it does not know is asked in the terminal
3. asks you in the terminal for anything required it still cannot answer, and remembers the answer.
   The same question in different words on a later form is answered from memory
4. stops for review: edit anything in the browser, press Enter in the terminal to submit
   (`s` skips, `q` quits). Edits you make are learned too
5. confirms the submission, saves screenshots to `data/applications/`, and writes
   `applied <date>` into the sheet's `Status`

CAPTCHAs are never bypassed: it pauses and you solve them in the window. Answers you type or edit
always win over AI-written ones, and essays are written fresh for each job. EEO questions (gender,
race, veteran, disability) use your setup answers, or "decline to self-identify" if you gave none.

### Hands-off

```powershell
.\autopilot.bat              # crawler in a second window + applier in watch mode here
.\autopilot.bat --remote     # same, but only remote internships get applied to
```

Watch mode (`apply --watch`) submits without review and never waits at the terminal:

- order: remote roles open to you (anywhere / your country) first, then remote with no stated limit,
  then on-site; newest first within each group. Remote roles limited to another country ("Remote (US)"
  when you live in India) are skipped: add `--any-remote` to include them. Full-time new-grad roles
  and PhD/MBA-only roles are skipped too
- after each submission the sheet row gets `Status = applied <date>` and an `Application_Record`
  link to `data/applications/records/<date>-<company>-<role>.md`: every answer sent, the cover
  letter, the contact person and hiring email for follow-up, screenshots and the job description
- every `APPLY_WATCH_MIN` (20) minutes it re-exports the sheet from the DB and picks up new postings
- at most `APPLY_DAILY_CAP` (40) submissions a day, `APPLY_GAP_SEC` (45) seconds apart
- a question it cannot answer parks the posting as `needs your input` (sheet Notes) and beeps; run
  `apply --pending` when convenient, answer once, and every later form reuses it. Parked postings
  are retried automatically after you answer anything new
- a CAPTCHA beeps and waits 3 minutes for you to solve it in the window, then parks the posting
- if the form gives no clear confirmation it is marked `unconfirmed` with a screenshot and never
  re-sent, so nothing is submitted twice

| Command | What it does |
|---|---|
| `apply --watch` | run forever, as above (`--remote` to restrict to remote roles) |
| `apply --pending` | the parked postings, interactively |
| `apply --remote` | only remote postings |
| `apply --any-remote` | also remote roles limited to another country |
| `apply --dry-run` | fill forms but never submit |
| `apply --auto` | submit without review when nothing is missing (or `APPLY_AUTO_SUBMIT=true`) |
| `apply --url <link>` | one posting, not from the sheet |
| `apply --company X` / `--region US` | filter the queue |
| `setup --rebuild` / `setup --all` | re-read the resume / re-ask the one-time questions |
| `answers` | list learned answers; `--forget ID`, `--set "question" "answer"` |
| `status` | counts and recent attempts |

Learned answers, application history and the browser profile (cookies, board logins) live in
`data/`, so nothing is entered twice.

## Ground rules

No LinkedIn scraping. Public pages, public GitHub profiles, public job boards and filings only.
EU contacts are personal data under GDPR. Keep outreach one-to-one and relevant, and remove anyone who asks.

## Contact finder (enricher)

`enricher/` finds **Indian** companies hiring for my roles (Internshala/Naukri listings, Entrackr/Inc42 funding
news, YC, HN), picks the right person to email (founder/CTO/eng head by company type), guesses and **proves** the
email address (MX + SMTP RCPT probe, catch-all aware) and writes only proven contacts to its own CSVs. It never
touches `sheets/` or `data/outreach.db` (read-only dedupe/feedback) and has its own venv, DB and port.

Controlled from the app (sidebar **Contact finder**). From a terminal: `enricher.bat run | stop | agents |
status | budget | export | revalidate | verify a@b.c | profile build`.
Main input: `Company_contacts.csv` (read-only). Outputs: **`sheets/Enriched_Contacts.csv`** (verified contacts only,
emailer format; `email.bat --csv sheets\Enriched_Contacts.csv`) and `data/enricher/connections.csv` (everything, with
its proof level L1 published / L2 delivered / L3 format proven / L4 SMTP / L5-L6 parked). Plan: `PLAN.md`; docs: `docs/enricher/` (sources, decisions, flows, ops).
Tests: `.venv\Scripts\python -m pytest`.
