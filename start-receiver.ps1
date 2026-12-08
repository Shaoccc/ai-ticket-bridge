$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$env:AI_TICKETS_CONFIG = Join-Path $Root "config\config.json"
$env:PYTHONUNBUFFERED = "1"
$Py = Join-Path $env:USERPROFILE ".local\bin\python3.13.exe"
if (-not (Test-Path $Py)) {
  $cmd = Get-Command python3.13 -ErrorAction SilentlyContinue
  if ($cmd) { $Py = $cmd.Source } else { throw "python3.13.exe not found under ~/.local/bin" }
}
Write-Host "Using $Py"
Write-Host "Config $env:AI_TICKETS_CONFIG"
& $Py (Join-Path $Root "receiver\spec_receiver.py")
