# Starts the AgentVault gateway on http://localhost:8000 with one or more real LLM providers enabled at once.
#
#   powershell -ExecutionPolicy Bypass -File backend\tools\start_gateway_providers.ps1 -Providers openai,anthropic
#
# - Asks for each provider's key with hidden typing (unless its variable, e.g. OPENAI_API_KEY, is already set in this
#   window). Keys live only in this window's memory: they are not saved, printed or written to any file.
# - Each request goes to the provider that serves its model (gpt-* to OpenAI, claude-* to Anthropic, ...). Projects
#   choose providers through their allowed models. See docs/providers.md.
# - Uses the same database as before (backend\dow_gateway.db), so your console login still works.
# - Keep this window open while you use the console. Press Ctrl+C here to stop the gateway.

param([Parameter(Mandatory = $true)][string[]]$Providers)

$ErrorActionPreference = "Stop"
$backend = Split-Path -Parent $PSScriptRoot
Set-Location $backend
$python = Join-Path $backend ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Host "Could not find $python . Set up backend\.venv first (see docs/installation.md)." -ForegroundColor Red
    exit 1
}

$keyVars = @{
    gemini = "GEMINI_API_KEY"; openai = "OPENAI_API_KEY"; anthropic = "ANTHROPIC_API_KEY"; groq = "GROQ_API_KEY";
    deepseek = "DEEPSEEK_API_KEY"; mistral = "MISTRAL_API_KEY"; xai = "XAI_API_KEY";
    openrouter = "OPENROUTER_API_KEY"; together = "TOGETHER_API_KEY"; ollama = ""
}
$ids = @($Providers | ForEach-Object { $_ -split "," } | ForEach-Object { $_.Trim().ToLower() } | Where-Object { $_ })
foreach ($id in $ids) {
    if (-not $keyVars.ContainsKey($id)) {
        Write-Host "Unknown provider '$id'. Known: $($keyVars.Keys -join ', ')" -ForegroundColor Red
        exit 2
    }
    $var = $keyVars[$id]
    if ($var -and -not [Environment]::GetEnvironmentVariable($var)) {
        $secure = Read-Host "Paste your $id API key (typing is hidden)" -AsSecureString
        $plain = [System.Net.NetworkCredential]::new('', $secure).Password
        if (-not $plain) { Write-Host "No key entered for $id." -ForegroundColor Red; exit 2 }
        [Environment]::SetEnvironmentVariable($var, $plain, "Process")
    }
}

$busy = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
if ($busy) {
    $procId = ($busy | Select-Object -First 1).OwningProcess
    $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$procId"
    Write-Host "Port 8000 is already in use by process $procId :" -ForegroundColor Yellow
    Write-Host "  $($proc.CommandLine)"
    $answer = Read-Host "Stop it so the gateway can restart with your providers? (y/n)"
    if ($answer -ne "y") { Write-Host "Nothing changed."; exit 1 }
    Stop-Process -Id $procId -Force
    Start-Sleep -Seconds 2
}

$env:DOW_ENV = "development"
$env:DOW_PROVIDERS = ($ids -join ",")
Write-Host ""
Write-Host "Starting the gateway with providers: $($env:DOW_PROVIDERS) on http://localhost:8000 ..." -ForegroundColor Green
Write-Host "Console: http://localhost:8000/dashboard   (keep this window open; Ctrl+C stops it)"
Write-Host ""
& $python -m uvicorn app.main:app --port 8000
