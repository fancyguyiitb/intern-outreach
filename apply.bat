@echo off
rem Apply to the open postings in sheets\Intern_Applications.csv in a visible browser.
rem Extra arguments pass through, e.g.  apply.bat --limit 5   or   apply.bat --watch --remote
cd /d "%~dp0"
set PY=python
if exist "%~dp0..\.venv\Scripts\python.exe" set PY="%~dp0..\.venv\Scripts\python.exe"
rem the shared venv of this repo (start.bat setup) wins over the older ..\.venv
if exist "%~dp0.venv\Scripts\python.exe" set PY="%~dp0.venv\Scripts\python.exe"
%PY% -m applier apply %*
