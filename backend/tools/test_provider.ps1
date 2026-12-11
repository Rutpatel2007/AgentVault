# Tests one LLM provider through the AgentVault gateway with your own API key (tools/provider_check.py).
#
#   powershell -ExecutionPolicy Bypass -File backend\tools\test_provider.ps1 -Provider openai
#   powershell -ExecutionPolicy Bypass -File backend\tools\test_provider.ps1 -Provider anthropic -Model claude-haiku-5-5
#   powershell -ExecutionPolicy Bypass -File backend\tools\test_provider.ps1 -List
#
# - Asks for the provider's key with hidden typing (unless its variable, e.g. OPENAI_API_KEY, is already set in this
#   window). The key lives only in this window's memory: it is not saved, printed or written to any file.
# - Sends 2 small paid requests (about $0.0001 on the cheapest models), capped by -MaxUsd (default 0.05), after you
#   type yes. The budget and unknown-model checks are refused by the gateway before anything is sent.
# - Does not touch your console database: it uses a throwaway one, and does not need the gateway to be running.

param(
    [string]$Provider = "",
    [string]$Model = "",
    [double]$MaxUsd = 0.05,
    [switch]$List,
    [switch]$Mock
)

$ErrorActionPreference = "Stop"
$backend = Split-Path -Parent $PSScriptRoot
Set-Location $backend
$python = Join-Path $backend ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Host "Could not find $python . Set up backend\.venv first (see docs/installation.md)." -ForegroundColor Red
    exit 1
}
$env:PYTHONIOENCODING = "utf-8"

if ($List -or -not $Provider) {
    & $python -m tools.provider_check --list
    if (-not $Provider) { Write-Host "`nRun again with -Provider <id>, e.g. -Provider openai" }
    exit 0
}

$id = $Provider.ToLower()
# The variable the gateway reads for this provider's key (DOW_<ID>_API_KEY also works).
$keyVars = @{
    gemini = "GEMINI_API_KEY"; openai = "OPENAI_API_KEY"; anthropic = "ANTHROPIC_API_KEY"; groq = "GROQ_API_KEY";
    deepseek = "DEEPSEEK_API_KEY"; mistral = "MISTRAL_API_KEY"; xai = "XAI_API_KEY";
    openrouter = "OPENROUTER_API_KEY"; together = "TOGETHER_API_KEY"; ollama = ""
}
if (-not $keyVars.ContainsKey($id)) {
    Write-Host "Unknown provider '$Provider'. Known: $($keyVars.Keys -join ', ')" -ForegroundColor Red
    exit 2
}
$var = $keyVars[$id]
if ($var -and -not $Mock -and -not [Environment]::GetEnvironmentVariable($var)) {
    $secure = Read-Host "Paste your $Provider API key (typing is hidden)" -AsSecureString
    $plain = [System.Net.NetworkCredential]::new('', $secure).Password
    if (-not $plain) { Write-Host "No key entered." -ForegroundColor Red; exit 2 }
    [Environment]::SetEnvironmentVariable($var, $plain, "Process")
}

$argList = @("-m", "tools.provider_check", "--provider", $id, "--max-usd", "$MaxUsd")
if ($Model) { $argList += @("--model", $Model) }
if ($Mock) { $argList += "--mock" }
& $python @argList
exit $LASTEXITCODE
