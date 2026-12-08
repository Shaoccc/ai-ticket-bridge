# Start the ticket Worker.
# If config.json worker.visible = true (default) and this process is not already the
# dedicated Worker console, a new visible PowerShell window is opened to run the Worker.
# To disable: set worker.visible = false, or set env AI_TICKETS_WORKER_VISIBLE=0.
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$env:AI_TICKETS_CONFIG = Join-Path $Root "config\config.json"
$env:PYTHONUNBUFFERED = "1"
$Py = Join-Path $env:USERPROFILE ".local\bin\python3.13.exe"
if (-not (Test-Path $Py)) {
  $cmd = Get-Command python3.13 -ErrorAction SilentlyContinue
  if ($cmd) { $Py = $cmd.Source } else { throw "python3.13.exe not found under ~/.local/bin" }
}

$visible = $true
try {
  $cfg = Get-Content $env:AI_TICKETS_CONFIG -Raw -Encoding UTF8 | ConvertFrom-Json
  if ($null -ne $cfg.worker -and $null -ne $cfg.worker.visible) { $visible = [bool]$cfg.worker.visible }
} catch {}
if ($env:AI_TICKETS_WORKER_VISIBLE -eq "0") { $visible = $false }

if ($visible -and -not $env:AI_TICKETS_WORKER_CONSOLE) {
  $env:AI_TICKETS_WORKER_CONSOLE = "1"
  Start-Process -FilePath "powershell.exe" -ArgumentList @(
    "-NoExit", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`""
  ) -WorkingDirectory $Root
  Write-Host "Worker started in a new visible PowerShell window."
  exit 0
}

try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
$Host.UI.RawUI.WindowTitle = "AI Ticket Worker"
Write-Host "Using $Py"
Write-Host "Config $env:AI_TICKETS_CONFIG"
Write-Host "Log dir: $(Join-Path $Root 'logs')"
& $Py (Join-Path $Root "worker\ticket_worker.py")
