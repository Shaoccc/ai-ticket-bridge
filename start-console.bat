@echo off
setlocal
cd /d "%~dp0"
set "AI_TICKETS_CONFIG=%~dp0config\config.json"

set "PYW=%USERPROFILE%\AppData\Roaming\uv\python\cpython-3.13-windows-x86_64-none\pythonw.exe"
if not exist "%PYW%" set "PYW=%USERPROFILE%\.local\bin\python3.13.exe"
if not exist "%PYW%" (
  echo [ERROR] Python not found.
  pause
  exit /b 1
)
if not exist "%~dp0console\app.py" (
  echo [ERROR] console\app.py not found.
  pause
  exit /b 1
)
start "AI Ticket Bridge" "%PYW%" "%~dp0console\app.py"
endlocal
