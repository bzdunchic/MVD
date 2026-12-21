@echo off
rem ============================================================
rem  MVD database repair - Windows. ASCII only (agent rule 9).
rem  Use it when start.bat says: "database disk image is malformed".
rem  Safe: the original file is copied to data\backup first, nothing
rem  is deleted. Run it again if it says the file is busy - it resumes.
rem ============================================================
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

echo.
echo [MVD] REPAIR. Before we start, close ALL other MVD windows
echo [MVD] (any black window running python). If repair says the file
echo [MVD] is busy, reboot the PC and run repair.bat again - it continues.
echo.
pause

where python >nul 2>nul
if errorlevel 1 (
  echo [MVD] Python not found in PATH. Install Python 3.11 from python.org.
  pause
  exit /b 1
)

python tools\db_doctor.py --repair --force
set RC=%ERRORLEVEL%

echo.
if "%RC%"=="0" (
  echo [MVD] OK. Now run start.bat.
) else (
  echo [MVD] Repair did not finish with code 0.
  echo [MVD] Run repair.bat ONE MORE TIME (it resumes from the saved copy),
  echo [MVD] or reboot and run it again.
  echo [MVD] Then send data\logs\db-repair-*.log to the assistant.
)
pause
endlocal
