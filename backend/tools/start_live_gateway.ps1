# Starts the AgentVault gateway on http://localhost:8000 with a REAL Gemini key, for tools/live_demo.py.
#
#   powershell -ExecutionPolicy Bypass -File backend\tools\start_live_gateway.ps1
#
# - Asks for your Gemini key with hidden typing (unless GEMINI_API_KEY is already set in this window).
#   The key lives only in this window's memory: it is not saved, printed or written to any file.
# - Uses the same database as before (backend\dow_gateway.db), so your console login still works.
# - Turns on two things the live demo checks: alerts to a local webhook (DOW_NOTIFY_ALLOW_PRIVATE_NETWORKS=1)
#   and the /metrics endpoint (a random token, saved for the demo in tools\live_results\.metrics_token).
# - Keep this window open while you use the console. Press Ctrl+C here to stop the gateway.

$ErrorActionPreference = "Stop"
$backend = Split-Path -Parent $PSScriptRoot
Set-Location $backend

$python = Join-Path $backend ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Host "Could not find $python . Set up backend\.venv first (see docs/live-demo.md)." -ForegroundColor Red
    exit 1
}

# Something already on port 8000 is usually the gateway you started earlier without a key.
$busy = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
if ($busy) {
    $procId = ($busy | Select-Object -First 1).OwningProcess
    $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$procId"
    Write-Host "Port 8000 is already in use by process $procId :" -ForegroundColor Yellow
    Write-Host "  $($proc.CommandLine)"
    $answer = Read-Host "Stop it so the gateway can restart with your key? (y/n)"
    if ($answer -ne "y") { Write-Host "Nothing changed."; exit 1 }
    Stop-Process -Id $procId -Force
    Start-Sleep -Seconds 2
}

if (-not $env:GEMINI_API_KEY) {
    $env:GEMINI_API_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'Paste your Gemini API key (typing is hidden)' -AsSecureString)).Password
}
if (-not $env:GEMINI_API_KEY) { Write-Host "No key entered." -ForegroundColor Red; exit 1 }

$results = Join-Path $backend "tools\live_results"
New-Item -ItemType Directory -Force $results | Out-Null
$bytes = New-Object byte[] 24
[System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
$metricsToken = [Convert]::ToBase64String($bytes).Replace('+', '-').Replace('/', '_').TrimEnd('=')
[System.IO.File]::WriteAllText((Join-Path $results ".metrics_token"), $metricsToken)

$env:DOW_ENV = "development"
$env:GEMINI_MODEL = "gemini-3.5-flash-lite"
$env:DOW_NOTIFY_ALLOW_PRIVATE_NETWORKS = "1"
$env:DOW_METRICS_TOKEN = $metricsToken

Write-Host ""
Write-Host "Starting the gateway with your Gemini key on http://localhost:8000 ..." -ForegroundColor Green
Write-Host "Console: http://localhost:8000/dashboard   (keep this window open; Ctrl+C stops it)"
Write-Host ""
& $python -m uvicorn app.main:app --port 8000
