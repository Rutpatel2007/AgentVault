#!/usr/bin/env bash
# A throwaway development gateway with demo traffic, for screenshots and manual review of the console.
# Starts tools/mock_upstream.py on :9000 (free, deterministic) and points the gateway at it with
# DOW_EXECUTION_MODE=mock, so every request is labelled MOCK_PROVIDER. Then sends real traffic through the gateway.
# Needs uvicorn and the backend requirements on PATH. Never point it at a real deployment.
set -e
here="$(cd "$(dirname "$0")" && pwd)"
pkill -f "uvicorn tools.mock_upstream:app --port 9000" || true
(cd "$here/../../backend" && nohup uvicorn tools.mock_upstream:app --port 9000 > /tmp/mock-upstream.log 2>&1 &)
EXTRA_ENV="DOW_UPSTREAM_BASE_URL=http://127.0.0.1:9000/v1 DOW_UPSTREAM_API_KEY=mock DOW_EXECUTION_MODE=mock" bash "$here/seed-dev-gateway.sh"
python3 "$here/demo-traffic.py" --minutes "${MINUTES:-8}"
