# Running the enricher

Everything it writes lives in `data/enricher/` (git-ignored):
`enricher.db` (SQLite), `connections.csv` (every contact, with proof), `connections_ready.csv`
(emailer format, verified people only), `profile.yaml`, `skills_profile.json`, `settings.local.yaml`, `presets/`.

## First time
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
.\enricher.bat run --ui                  # pipeline + http://127.0.0.1:8775 ; Ctrl+C stops cleanly
.\enricher.bat status                    # counts per stage, companies/contacts, recent errors
.\enricher.bat budget                    # $ vs caps
.\enricher.bat export                    # rewrite the CSVs now
.\enricher.bat pause verify / resume all
```
`run` re-arms discovery on its own (funding news weekly, job boards daily, openings re-crawled every 7 days),
writes the CSVs every 15 min and pulls bounces/replies from the tracker DB every 30 min.

## Always-on (Windows Task Scheduler)
Action: `cmd /c "C:\...\intern-outreach\enricher.bat run"` — trigger "At log on", "Restart on failure" every 5 min.
Power plan: Sleep = Never when plugged in. Logs: `logs\enricher.log` (10 MB × 5). Stop: close the window or
Ctrl+C; unfinished jobs stay queued and resume next start (jobs stuck `running` > 15 min are recovered).

## Merging into the sender later
1. Run for a week; spot-check `ready` rows in the UI (Review) and send a handful by hand.
2. Add the file as a third sheet for the tracker/emailer: `TRACKER_SHEETS=...,Enricher=data/enricher/connections_ready.csv`
   (or `email.bat --csv data\enricher\connections_ready.csv`). The enricher never overwrites a `Status` it finds there.
3. Feedback then closes the loop automatically: bounces in `outreach.db` → `invalid` + suppression here.

## Safety switches (settings.local.yaml)
`smtp.mode: no_smtp` (set by preflight when port 25 is closed) · `budgets.openai_monthly_usd` ·
`jobboards.enabled: []` to stop board reads · `scoring.allow_catchall_with_strong_pattern` must stay `false`.
