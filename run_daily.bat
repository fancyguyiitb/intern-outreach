@echo off
rem Daily refresh: find new startups, crawl up to 400 sites, merge new rows into the two sheets.
rem Schedule it in Task Scheduler, or just double-click.
cd /d "%~dp0"
set PY=python
if exist "%~dp0..\.venv\Scripts\python.exe" set PY="%~dp0..\.venv\Scripts\python.exe"
if exist "%~dp0.venv\Scripts\python.exe" set PY="%~dp0.venv\Scripts\python.exe"
%PY% -m radar run --limit 400
%PY% -m radar export
