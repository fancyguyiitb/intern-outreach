@echo off
rem Hands-off mode. Opens the crawler in its own window (finds startups + remote internships, refreshes the
rem sheets) and runs the applier here in watch mode: it auto-submits tech internships, remote ones first,
rem re-checks for new postings every 20 min, and parks anything that needs you. Ctrl+C stops each window.
rem Extra arguments go to the applier, e.g.  autopilot.bat --remote
cd /d "%~dp0"
set PY=python
if exist "%~dp0..\.venv\Scripts\python.exe" set PY="%~dp0..\.venv\Scripts\python.exe"
rem the shared venv of this repo (start.bat setup) wins over the older ..\.venv
if exist "%~dp0.venv\Scripts\python.exe" set PY="%~dp0.venv\Scripts\python.exe"
start "intern-outreach crawler" cmd /k %PY% -m radar crawl
%PY% -m applier apply --watch %*
