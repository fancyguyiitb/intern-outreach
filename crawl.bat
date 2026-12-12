@echo off
rem Continuous mode: keeps discovering and crawling startups until you press Ctrl+C.
rem Sheets are refreshed every 15 minutes and again when you stop it.
cd /d "%~dp0"
set PY=python
if exist "%~dp0..\.venv\Scripts\python.exe" set PY="%~dp0..\.venv\Scripts\python.exe"
if exist "%~dp0.venv\Scripts\python.exe" set PY="%~dp0.venv\Scripts\python.exe"
%PY% -m radar crawl %*
