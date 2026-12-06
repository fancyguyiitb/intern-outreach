# intern-outreach

One repo for the whole internship outreach loop:

1. **radar** finds recently funded small/mid US and EU startups, the people who work there, their
   emails and their open internships. Everything lands in a local SQLite DB that grows each run.
2. **emailer** sends personalised emails (resume attached) from Gmail and tracks a `Status` per row.

```
radar run  ->  data/radar.db  ->  radar export  ->  sheets/Startup_Contacts.csv     ->  emailer
                                               ->  sheets/Intern_Applications.csv  ->  you apply
```

## Layout

```
radar/                 crawler package (python -m radar ...)
emailer/               email_sender.py + templates/
sheets/                Company_DB.csv           your original contact list (emailer default)
                       Startup_Contacts.csv     contacts found by radar, same 4-column format
                       Intern_Applications.csv  internship postings and leads with links
data/radar.db          crawl database
run_daily.bat          radar run + export
```

`sheets/`, `data/`, `resume.pdf` and `.env` are git-ignored: they hold personal data.

## Setup

```powershell
pip install -r requirements.txt
copy .env.example .env      # fill in Gmail address + app password, resume link
```

## Daily loop

```powershell
run_daily.bat                                   # or: python -m radar run ; python -m radar export
python emailer\email_sender.py --startups       # email the radar contacts
python emailer\email_sender.py                  # email your original Company_DB.csv
python emailer\email_sender.py --csv path.csv   # any other sheet
python emailer\email_sender.py --startups preview 0
```

The emailer asks for a row range and a mode (`send`, `followup`, `preview`). It only sends `send`
to rows with Status `null` and `followup` to rows with Status `email_sent`, then writes the new
Status back. Keep `TEST_MODE` / `DRY_RUN` on until a preview looks right.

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
python -m radar run [--sources yc,hn,news,sec] [--limit N] [--workers N]
python -m radar discover          # only pull new companies
python -m radar enrich --limit N  # only crawl sites
python -m radar export [--min-confidence found|pattern|guess]
python -m radar stats
python -m radar show <company>    # everything known about one company
```

## Radar sources

| Source | Gives |
|---|---|
| Y Combinator public API (yc-oss mirror) | last 6 batches with team size, site, location |
| Hacker News "Who is hiring?" | current and last month, often with direct emails and intern mentions |
| Funding RSS: TechCrunch, Crunchbase News, EU-Startups, Tech.eu, Sifted, Silicon Canals, UKTN, Google News | "X raises $Y seed / Series A" |
| SEC EDGAR Form D | US private raises and officer names. Off until `SEC_USER_AGENT` is set |

Per company it crawls only the company's own site (robots.txt respected, 1 req/s per domain):
team/about/careers pages, JSON-LD, mailto links, GitHub org public members, ATS job boards. Emails
get a confidence: `found` (on a page), `pattern` (company's own format), `guess` (MX exists, common
format). Advisors, investors and testimonial quotes are tagged as mentions and never emailed.

## Ground rules

No LinkedIn scraping. Public pages, public GitHub profiles, public job boards and filings only.
EU contacts are personal data under GDPR. Keep outreach one-to-one and relevant, and remove anyone who asks.
