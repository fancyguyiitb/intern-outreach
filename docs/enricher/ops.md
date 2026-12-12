# Running the enricher

Inputs (read-only): `Company_contacts.csv` (main list), `sheets/Company_DB.csv` + `sheets/Startup_Contacts.csv`
(dedupe + format evidence), `data/outreach.db` (tracker: dedupe, deliveries, bounces).
Outputs: **`sheets/Enriched_Contacts.csv`** (the verified sheet, emailer format: Name, Company, Email, Status;
proof levels L1-L4 only) and `data/enricher/connections.csv` (every contact with its proof level and sources).
Everything else lives in `data/enricher/` (git-ignored): `enricher.db`, `profile.yaml`, `skills_profile.json`,
`settings.local.yaml`, `presets/`. Agent logs: `logs/agents/<agent>.log`.

## In the app (normal use)
`start.bat` → sidebar **Contact finder**: *Find contacts* (Start / Stop / Pause, stages, agents, sources with "Run now",
proof levels, budget, actions: write CSVs, re-check people, retry failed jobs, port-25 test, build skills profile),
*Found contacts* (verified / waiting / parked / invalid, suppress, re-check), *Finder settings* (profile, budgets,
search limits, workers per stage, autostart). The finder runs detached: closing the app does not stop it.
Send its results from **Send emails** / **Scheduled** with the sheet **Enriched_Contacts**.

## First time (terminal, optional)
```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r enricher\requirements.txt
.\.venv\Scripts\playwright install chromium
.\enricher.bat preflight                 # port-25 test (+ calibration if data\enricher\calibration.csv exists)
.\enricher.bat profile build             # resume.pdf -> skills profile (one LLM call, ~$0.01)
.\enricher.bat profile show              # check roles / keywords; edit data\enricher\profile.yaml or use the UI
```
Calibration file: `data\enricher\calibration.csv` with header `email,expected` and ~20 real + ~10 fake addresses.

## Every day
```powershell
.\enricher.bat run --ui                  # all agents (one process each) + http://127.0.0.1:8775 ; Ctrl+C stops cleanly
.\enricher.bat agents                    # which agents are alive, jobs done, errors, restarts
.\enricher.bat stop                      # stop a running `run` from another window / Task Scheduler
.\enricher.bat verify someone@company.in # explain one address's proof level
.\enricher.bat revalidate               # after a rules update: re-check people already found, withdraw bad rows
.\enricher.bat status                    # counts per stage, companies/contacts, recent errors
.\enricher.bat budget                    # $ vs caps
.\enricher.bat export                    # rewrite the CSVs now
.\enricher.bat pause verify / resume all
```
`run` re-arms discovery on its own (funding news weekly, job boards daily, openings re-crawled every 7 days),
writes the CSVs every 15 min and pulls bounces/replies from the tracker DB every 30 min.

## Always-on (Windows Task Scheduler)
Tick "Start the finder automatically" in Finder settings and schedule `start.bat` "At log on"; or schedule
`cmd /c "C:\...\intern-outreach\enricher.bat run"` for the finder alone — "Restart on failure" every 5 min.
Power plan: Sleep = Never when plugged in. Logs: `logs\enricher.log` (supervisor) and `logs\agents\*.log` (one per agent, rotated at 10 MB). Stop: close the window or
Ctrl+C; unfinished jobs stay queued and resume next start (jobs stuck `running` > 15 min are recovered).

## Sending from the verified sheet
`email.bat --csv sheets\Enriched_Contacts.csv` sends only rows whose Status is `null`. Rows marked `wait_canary`
become `null` by themselves once the domain's first email was delivered (72 h, no bounce in the tracker); rows that
lose their proof become `withdrawn`. Statuses the emailer writes (email_sent, ...) are never changed.

## Merging into the sender later
1. Run for a week; spot-check `ready` rows in the UI (Review) and send a handful by hand.
2. Add the verified sheet for the tracker: `TRACKER_SHEETS=...,Enriched_Contacts=sheets/Enriched_Contacts.csv`.
   The enricher never overwrites a Status it does not own (it only manages `null`, `wait_canary`, `withdrawn`).
3. Feedback then closes the loop automatically: bounces in `outreach.db` → `invalid` + suppression here.

## Search
DuckDuckGo (no key) up to `search.max_queries_per_day` (500). Optional Brave fallback: put `BRAVE_API_KEY=...` in `.env`;
it is used only when DuckDuckGo is out or empty, max `search.brave_daily_max` (30) a day and `budgets.brave_monthly_queries`
(900) a month, inside Brave's free credit. `enricher.bat budget` shows today's DuckDuckGo and Brave usage.

## Safety switches (settings.local.yaml)
`smtp.mode: auto` (probe only while port 25 works; `no_smtp` to never probe) · `search.provider: none` to stop web search ·
`agents.sources` / `agents.stages` to run fewer agents · `budgets.openai_monthly_usd` ·
`jobboards.enabled: []` to stop board reads · `scoring.allow_catchall_with_strong_pattern` must stay `false`.
