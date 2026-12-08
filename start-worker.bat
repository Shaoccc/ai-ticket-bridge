@echo off
setlocal
cd /d "%~dp0"
title AI Ticket Worker
set "AI_TICKETS_CONFIG=%~dp0config\config.json"
set "PYTHONUNBUFFERED=1"
set "PYTHONIOENCODING=utf-8"
rem This window is already visible, so do not let the Worker spawn another console.
set "AI_TICKETS_WORKER_CONSOLE=1"

set "PY=%USERPROFILE%\.local\bin\python3.13.exe"
if not exist "%PY%" (
  for /f "delims=" %%i in ('where python3.13 2^>nul') do (
    if not defined PYFOUND set "PY=%%i" & set "PYFOUND=1"
  )
)
if not exist "%PY%" (
  echo [ERROR] python3.13.exe not found: %USERPROFILE%\.local\bin\python3.13.exe
  pause
  exit /b 1
)
if not exist "%AI_TICKETS_CONFIG%" (
  echo [ERROR] config not found: %AI_TICKETS_CONFIG%
  pause
  exit /b 1
)
if not exist "%~dp0logs" mkdir "%~dp0logs"

echo ============================================
echo  AI Ticket Worker
echo  Python: %PY%
echo  Config: %AI_TICKETS_CONFIG%
echo  Logs:   %~dp0logs
echo  Close this window or press Ctrl+C to stop.
echo ============================================
"%PY%" "%~dp0worker\ticket_worker.py"
set "EC=%ERRORLEVEL%"
echo.
echo Worker exited with code %EC%.
pause
endlocal
