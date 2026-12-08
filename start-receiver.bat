@echo off
setlocal
cd /d "%~dp0"
title AI Ticket Receiver
set "AI_TICKETS_CONFIG=%~dp0config\config.json"
set "PYTHONUNBUFFERED=1"
set "PYTHONIOENCODING=utf-8"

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

echo ============================================
echo  AI Ticket Receiver   http://127.0.0.1:47821
echo  Python: %PY%
echo  Config: %AI_TICKETS_CONFIG%
echo  Close this window or press Ctrl+C to stop.
echo ============================================
"%PY%" "%~dp0receiver\spec_receiver.py"
set "EC=%ERRORLEVEL%"
echo.
echo Receiver exited with code %EC%.
pause
endlocal
