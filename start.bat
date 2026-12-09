@echo off
rem One command: starts the tracker API (Python) and the UI (Next.js, live reload) in two terminal
rem windows, waits until the UI answers, then opens it in the browser. Close either window to stop it.
setlocal
cd /d "%~dp0"
set PY=python
if exist "%~dp0..\.venv\Scripts\python.exe" set PY="%~dp0..\.venv\Scripts\python.exe"
set API_PORT=8765
set UI_URL=http://localhost:3000/

if not exist "tracker\web\node_modules" (
  echo Installing UI dependencies once...
  pushd tracker\web
  call npm install --no-fund --no-audit
  popd
)

rem API server (skipped if it is already running)
netstat -ano | findstr /r /c:":%API_PORT% .*LISTENING" >nul
if errorlevel 1 (
  start "Outreach API  -  http://127.0.0.1:%API_PORT%" cmd /k %PY% -m tracker --no-browser --port %API_PORT%
) else (
  echo API already running on port %API_PORT%.
)

rem UI dev server (skipped if it is already running)
netstat -ano | findstr /r /c:":3000 .*LISTENING" >nul
if errorlevel 1 (
  start "Outreach UI  -  %UI_URL%" /d "%~dp0tracker\web" cmd /k npm run dev
) else (
  echo UI already running on port 3000.
)

echo Waiting for the API and the UI to come up...
set /a tries=0
:wait
curl -s -o nul http://127.0.0.1:%API_PORT%/api/settings || goto notyet
curl -s -o nul %UI_URL% && goto open
:notyet
set /a tries+=1
if %tries% geq 90 (
  echo Not up after 90 seconds: check the "Outreach API" and "Outreach UI" windows.
  exit /b 1
)
ping -n 2 127.0.0.1 >nul
goto wait

:open
start "" %UI_URL%
echo Opened %UI_URL%  (API: http://127.0.0.1:%API_PORT%)
endlocal
