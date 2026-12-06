@echo off
rem Daily refresh: find new startups, crawl up to 400 sites, merge new rows into the two sheets.
rem Schedule it in Task Scheduler, or just double-click.
cd /d "%~dp0"
python -m radar run --limit 400
python -m radar export
