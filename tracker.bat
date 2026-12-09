@echo off
rem Outreach tracker: local web UI at http://127.0.0.1:8765 (Gmail replies, AI triage, sending, dashboard).
rem   tracker.bat             open the UI (builds it first if needed)
rem   tracker.bat sync        one Gmail sync + reply analysis from the terminal, no UI
rem   tracker.bat rebuild     rebuild the UI after editing tracker\web
cd /d "%~dp0"
set PY=python
if exist "%~dp0..\.venv\Scripts\python.exe" set PY="%~dp0..\.venv\Scripts\python.exe"

if /i "%1"=="rebuild" (
  if exist "tracker\web\out" rmdir /s /q "tracker\web\out"
  shift
)
if not exist "tracker\web\out\index.html" (
  echo Building the UI once ^(needs Node.js^)...
  pushd tracker\web
  if not exist node_modules call npm install --no-fund --no-audit
  call npm run build
  popd
)
if /i "%1"=="rebuild" exit /b 0
%PY% -m tracker %*
