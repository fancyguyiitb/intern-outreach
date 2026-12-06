@echo off
rem Apply to the open postings in sheets\Intern_Applications.csv in a visible browser.
rem Extra arguments pass through, e.g.  apply.bat --limit 5   or   apply.bat --region US
cd /d "%~dp0"
python -m applier apply %*
