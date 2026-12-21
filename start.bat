@echo off
rem ============================================================
rem  MVD launcher - Windows. ASCII only (agent rule 9).
rem  Usage:  start.bat            start on default port 8788
rem          start.bat 9000       start on another port
rem          start.bat --doctor   self-check, no server
rem          start.bat --repair   diagnose + repair data\mvd.db (keeps a backup)
rem          repair.bat         same repair, standalone window (recommended)
rem  The window NEVER closes silently: on any error it prints
rem  data\logs\boot-error.log and waits for Enter.
rem ============================================================
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
set PYTHONDONTWRITEBYTECODE=

set PORT=%1
if "%PORT%"=="" set PORT=8788

where python >nul 2>nul
if errorlevel 1 (
  echo [MVD] Python not found in PATH.
  echo [MVD] Install Python 3.11 from python.org and tick "Add Python to PATH".
  echo [MVD] Then run start.bat again.
  pause
  exit /b 1
)

python -c "import sys;print('[MVD] Python '+sys.version.split()[0]+' -> '+sys.executable)"
if errorlevel 1 (
  echo [MVD] Python is broken. Reinstall Python 3.11.
  pause
  exit /b 1
)

if not exist "data\logs" mkdir "data\logs"

if "%1"=="--doctor" (
  python mvd.py --doctor
  pause
  exit /b 0
)

if "%1"=="--repair" (
  echo [MVD] database repair: backup - salvage - rebuild from data\raw
  python mvd.py --repair %2 %3
  pause
  exit /b 0
)

if not exist "secrets\truestats.env" (
  echo [MVD] WARNING: secrets\truestats.env not found.
  echo [MVD] Put TRUESTATS_TOKEN=ts_... there, or set it in the app:
  echo [MVD] tab "Settings and sync". Without it only local data works.
)

rem --- fast syntax check; a failure must be visible, not a closed window
python -m compileall -q app mvd.py >nul 2>nul
if errorlevel 1 (
  echo [MVD] Syntax error in project files. Details:
  python -m compileall -q app mvd.py
  pause
  exit /b 1
)

echo [MVD] starting server on port %PORT% ... browser opens when it is ready.
echo [MVD] stop: Ctrl+C in this window.
if "%1"=="" (
  python mvd.py 8788
) else (
  python mvd.py %*
)
set RC=%ERRORLEVEL%

if not "%RC%"=="0" (
  echo.
  echo [MVD] ---------------------------------------------------------
  echo [MVD] Server exited with code %RC%.
  if exist "data\logs\boot-error.log" (
    echo [MVD] ---- data\logs\boot-error.log ----
    type "data\logs\boot-error.log"
    echo [MVD] ---------------------------------
  )
  echo [MVD] Send this text to the assistant - it shows the exact cause.
  echo [MVD] Self-check without server:  start.bat --doctor
  echo [MVD] If the error mentions "database disk image is malformed":
  echo [MVD]     run  repair.bat   (double-click, it keeps a backup in data\backup)
  echo [MVD]     or   start.bat --repair
  echo [MVD] If repair says the file is busy: close all MVD windows, reboot,
  echo [MVD] run repair.bat again - it resumes and finishes the swap.
  pause
)
endlocal
