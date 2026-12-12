@echo off
rem Run the emailer on its own against the existing sheets (asks for a row range and a mode).
rem   email.bat                  sheets\Company_DB.csv
rem   email.bat --startups       sheets\Startup_Contacts.csv
rem   email.bat --csv path.csv   any other sheet
rem   email.bat preview 0        render both emails for row 0 in the browser
cd /d "%~dp0"
set PY=python
if exist "%~dp0..\.venv\Scripts\python.exe" set PY="%~dp0..\.venv\Scripts\python.exe"
rem the shared venv of this repo (start.bat setup) wins over the older ..\.venv
if exist "%~dp0.venv\Scripts\python.exe" set PY="%~dp0.venv\Scripts\python.exe"
%PY% emailer\email_sender.py %*
