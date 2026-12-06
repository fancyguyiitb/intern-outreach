@echo off
rem Continuous mode: keeps discovering and crawling startups until you press Ctrl+C.
rem Sheets are refreshed every 15 minutes and again when you stop it.
cd /d "%~dp0"
python -m radar crawl %*
