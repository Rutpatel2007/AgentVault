# Runs the live demo (tools/live_demo.py) against the gateway on http://localhost:8000.
#
#   powershell -ExecutionPolicy Bypass -File backend\tools\run_live_demo.ps1
#
# Start the gateway first with start_live_gateway.ps1 in another window. This window does not need your Gemini
# key: the gateway holds it. It asks for your console username and password (hidden), then takes ~10 minutes.
# Extra options are passed through, for example:  -File backend\tools\run_live_demo.ps1 --human-wait 120

$ErrorActionPreference = "Stop"
$backend = Split-Path -Parent $PSScriptRoot
Set-Location $backend
$python = Join-Path $backend ".venv\Scripts\python.exe"
$env:PYTHONIOENCODING = "utf-8"
& $python -m tools.live_demo @args
exit $LASTEXITCODE
