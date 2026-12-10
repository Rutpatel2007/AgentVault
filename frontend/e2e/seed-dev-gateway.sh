#!/usr/bin/env bash
# Starts a throwaway development gateway on :8765 (SQLite in /tmp/av.db) and seeds two operators, one project and
# three Security Lab scenarios through the real admin API. Used by console-smoke.cjs. Never point it at a real deployment.
pkill -f "uvicorn app.main:app --port 8765"; sleep 1; rm -f /tmp/av.db
cd "$(dirname "$0")/../../backend" && (DOW_DOTENV=0 DATABASE_URL=sqlite:////tmp/av.db DOW_ADMIN_TOKEN=bootstrap-token-for-browser-test-0001 DOW_ADMIN_TOKEN_AFTER_SETUP=1 DOW_ENV=development nohup env ${EXTRA_ENV} uvicorn app.main:app --port 8765 > /tmp/uv.log 2>&1 &)
for _ in $(seq 1 60); do curl -sf localhost:8765/health >/dev/null && break; sleep 0.5; done
H="Authorization: Bearer bootstrap-token-for-browser-test-0001"; J='content-type: application/json'; U=localhost:8765
curl -s -XPOST $U/admin/operators -H "$H" -H "$J" -d '{"username":"rut","password":"correct horse battery","role":"admin","display_name":"RUT"}' >/dev/null
curl -s -XPOST $U/admin/operators -H "$H" -H "$J" -d '{"username":"vera","password":"correct horse battery","role":"viewer"}' >/dev/null
curl -s -XPOST $U/admin/projects -H "$H" -H "$J" -d '{"name":"Support Copilot","budget_usd":50}' >/dev/null
for s in action_hold twin_live_comparison retry_storm; do curl -s -XPOST "$U/admin/lab/scenarios/$s/run" -H "$H" -H "$J" -d '{"wait":true}' >/dev/null; done
echo seeded
