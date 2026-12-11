@echo off
rem Contact Enricher (python -m enricher). Uses the enricher's own venv at .\.venv (not ..\.venv, which the tracker uses).
rem   enricher.bat preflight            port-25 test + calibration -> picks smtp / no_smtp mode
rem   enricher.bat profile build        resume.pdf -> skills profile (one LLM call)
rem   enricher.bat run                  start the pipeline (Ctrl+C stops cleanly)
rem   enricher.bat run --ui             pipeline + web UI at http://127.0.0.1:8775
rem   enricher.bat status | budget | export | pause | resume | discover yc | verify a@b.c
cd /d "%~dp0"
set PY=python
if exist "%~dp0.venv\Scripts\python.exe" set PY="%~dp0.venv\Scripts\python.exe"
set PYTHONIOENCODING=utf-8
%PY% -m enricher %*
