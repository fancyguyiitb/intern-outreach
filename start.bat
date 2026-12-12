@echo off
rem ============================================================================================
rem  Outreach: one app to find contacts, send emails and track replies.  http://127.0.0.1:8765
rem
rem    start.bat            open the app (sets up Python + the UI the first time). The contact finder is
rem                         started and stopped from the UI (sidebar: Contact finder) or by itself if
rem                         "Start the finder automatically" is ticked in Finder settings.
rem    start.bat rebuild    rebuild the UI after editing tracker\web, then open the app
rem    start.bat setup      (re)install Python packages, Chromium and the UI's Node packages
rem    start.bat dev        app API in one window + hot-reloading UI on http://localhost:3000
rem
rem  Closing this window stops the app (sending/scheduling/Gmail sync). The contact finder keeps running
rem  in the background until you press Stop on the "Find contacts" page.
rem ============================================================================================
setlocal
cd /d "%~dp0"
set "PY=%~dp0.venv\Scripts\python.exe"
set "PYTHONIOENCODING=utf-8"
set PORT=8765

if /i "%1"=="setup" goto setup
if not exist "%PY%" goto setup
goto checks

:setup
echo === Setting up Python (.venv) ===
where python >nul 2>nul || (echo Python 3.12+ is required: https://www.python.org/downloads/ & pause & exit /b 1)
if not exist "%PY%" python -m venv .venv || (echo Could not create .venv & pause & exit /b 1)
"%PY%" -m pip install --upgrade pip >nul
"%PY%" -m pip install -r requirements.txt -r enricher\requirements.txt || (echo pip install failed & pause & exit /b 1)
"%PY%" -m playwright install chromium
if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" pull qwen2.5:3b
echo === Setting up the UI (Node.js) ===
where npm >nul 2>nul || (echo Node.js is required to build the UI: https://nodejs.org/ & pause & exit /b 1)
pushd tracker\web
call npm install --no-fund --no-audit || (popd & echo npm install failed & pause & exit /b 1)
call npm run build || (popd & echo UI build failed & pause & exit /b 1)
popd
if /i "%1"=="setup" (echo Setup done. Run start.bat to open the app. & exit /b 0)

:checks
if not exist ".env" (
  echo No .env file: copy .env.example to .env and fill in your Gmail address, app password and OpenAI key.
  pause
  exit /b 1
)
if /i "%1"=="dev" goto dev
if /i "%1"=="rebuild" if exist "tracker\web\out" rmdir /s /q "tracker\web\out"
if not exist "tracker\web\out\index.html" (
  echo Building the UI ^(needs Node.js^)...
  pushd tracker\web
  if not exist node_modules call npm install --no-fund --no-audit
  call npm run build || (popd & echo UI build failed & pause & exit /b 1)
  popd
)

rem the free fallback AI model (Ollama) must be up for when OpenAI times out or runs out of credit
netstat -ano | findstr /r /c:":11434 .*LISTENING" >nul
if errorlevel 1 (
  if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" (
    start "" /b "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" serve >nul 2>nul
  ) else (
    echo Note: Ollama is not installed, so there is no free fallback when OpenAI is unavailable. https://ollama.com/download
  )
)

rem already running? just open it
netstat -ano | findstr /r /c:":%PORT% .*LISTENING" >nul
if not errorlevel 1 (
  echo The app is already running.
  start "" http://127.0.0.1:%PORT%/
  exit /b 0
)
title Outreach - http://127.0.0.1:%PORT%
"%PY%" -m tracker --port %PORT%
exit /b %errorlevel%

:dev
netstat -ano | findstr /r /c:":%PORT% .*LISTENING" >nul
if errorlevel 1 start "Outreach API - http://127.0.0.1:%PORT%" cmd /k ""%PY%" -m tracker --no-browser --port %PORT%"
if not exist "tracker\web\node_modules" (pushd tracker\web & call npm install --no-fund --no-audit & popd)
netstat -ano | findstr /r /c:":3000 .*LISTENING" >nul
if errorlevel 1 start "Outreach UI (dev) - http://localhost:3000" /d "%~dp0tracker\web" cmd /k npm run dev
echo Waiting for the dev UI...
set /a tries=0
:wait
curl -s -o nul http://127.0.0.1:%PORT%/api/settings || goto notyet
curl -s -o nul http://localhost:3000/ && goto open
:notyet
set /a tries+=1
if %tries% geq 90 (echo Not up after 90 seconds: check the two windows. & exit /b 1)
ping -n 2 127.0.0.1 >nul
goto wait
:open
start "" http://localhost:3000/
endlocal
