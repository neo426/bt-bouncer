@echo off
REM iFi GO blu Studio & BT Bouncer — Windows Standalone App Launcher
setlocal enabledelayedexpansion

set "APP_DIR=%~dp0"
if "%PORT%"=="" set "PORT=8765"
set "URL=http://127.0.0.1:%PORT%"

REM Prefer local .venv Python if present
set "PY_BIN=%APP_DIR%.venv\Scripts\python.exe"
if not exist "%PY_BIN%" set "PY_BIN=python"

REM Start backend if port is not listening yet
"%PY_BIN%" -c "import socket; s=socket.socket(); s.settimeout(0.4); s.connect(('127.0.0.1', %PORT%))" >nul 2>&1
if errorlevel 1 (
    start "iFi GO blu Studio Server" /min "%PY_BIN%" "%APP_DIR%run.py" --host 0.0.0.0 --port %PORT%
    timeout /t 2 /nobreak >nul
)

REM Open in clean standalone frameless app window (Edge or Chrome)
for %%B in (
    "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
    "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"
    "%ProgramFiles%\Google\Chrome\Application\chrome.exe"
    "%LocalAppData%\Google\Chrome\Application\chrome.exe"
) do (
    if exist %%B (
        start "" %%B --app=%URL% --window-size=1080,820
        exit /b 0
    )
)

start "" %URL%
