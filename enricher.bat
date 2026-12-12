@echo off
rem Contact finder from the terminal. Normally you control it in the app (start.bat -> sidebar "Contact finder").
rem   enricher.bat run                  start the pipeline in this window (Ctrl+C stops cleanly)
rem   enricher.bat stop                 stop a pipeline started from the app or another window
rem   enricher.bat preflight            port-25 test
rem   enricher.bat profile build        resume.pdf -> skills profile (one LLM call)
rem   enricher.bat status | budget | export | pause | resume | discover yc | verify a@b.c
cd /d "%~dp0"
set PY=python
if exist "%~dp0.venv\Scripts\python.exe" set PY="%~dp0.venv\Scripts\python.exe"
set PYTHONIOENCODING=utf-8
%PY% -m enricher %*
