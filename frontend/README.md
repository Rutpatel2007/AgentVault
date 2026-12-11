# AgentVault console

The operator web app for the gateway's admin API. React + TypeScript + Vite + Tailwind, served by the gateway itself
(same origin) at `/dashboard`, `/monitor`, `/projects` and the other console routes. Every value on screen comes from
the admin API; see [docs/frontend-backend-mapping.md](../docs/frontend-backend-mapping.md) for which endpoint backs what.

## Develop

```bash
cd frontend
npm ci
DOW_DEV_BACKEND=http://127.0.0.1:8000 npm run dev   # proxies /admin, /health and /lab to a running gateway
```

## Check

```bash
npx tsc -b && npx eslint . && npx vitest run && npx vite build
```

`vite build` writes `dist/`. The gateway serves it when `frontend/dist/index.html` exists (or `DOW_CONSOLE_DIR` points to a
build); without a build, `/` keeps redirecting to the Security Lab at `/lab`. The Docker image builds the console in a Node
stage and copies only `dist/` into the Python image.

Browser smoke test against a real, throwaway development gateway (needs Playwright):

```bash
npx vite build && ./e2e/seed-dev-gateway.sh && node e2e/console-smoke.cjs     # sign-in, sessions, 2FA, roles
MINUTES=8 ./e2e/demo-gateway.sh && node e2e/console-pages.cjs                  # every page, with real traffic
```

`demo-gateway.sh` starts the free mock upstream (`backend/tools/mock_upstream.py`) and points the throwaway gateway at it
with `DOW_EXECUTION_MODE=mock`, then sends traffic through the gateway's real `/v1/chat/completions` endpoint with
project keys. Every request is labelled `MOCK_PROVIDER`; no real provider is called.

## Pages

| Route | What it shows | Main endpoints |
|---|---|---|
| `/dashboard` | KPIs, spend and outcome charts, budget utilisation, ladder actions, recent requests, attention | `GET /admin/spend`, `/usage`, `/monitor`, `/approvals`, `/held-runs` |
| `/monitor` | Request feed (polling), filters, request evidence and trace | `GET /admin/monitor`, `GET /admin/requests/{id}` |
| `/projects` | Projects, keys, policy, reconciliation (`?project=<id>` for detail) | `GET/POST/PATCH /admin/projects`, `/keys`, `/reconciliation` |
| `/agents` | Agent budgets, spend, recent requests, kill switch | `/usage`, `/spend?agent_id=`, `PUT /budgets` |
| `/budgets` | Budget hierarchy, run trees, the enforcement ladder and policy | `/usage`, `PUT /budgets`, `PATCH /projects/{id}`, `/runs/{run}` |
| `/digital-twin` | Plan preview (SIMULATED), accuracy, per-run comparison | `POST /twin/preview`, `/prediction-accuracy`, `/twin/{run}` |
| `/security-lab` | Scenario catalogue, runs, protected vs unprotected | `/admin/lab/*` |
| `/audit` | Audit log, chain verification, evidence export and verification | `/admin/audit`, `/audit/verify`, `/evidence` |
| `/alerts` | Approvals, held runs, refusals, notification channels, deliveries | `/approvals`, `/held-runs`, `/runs/{run}/resolve`, `/notifications/*` |
| `/settings` | Profile, two-factor, sign out, operators (admin) | `/admin/me`, `/mfa/*`, `/operators` |

## Rules this code follows

- One API client (`src/services/api/client.ts`): timeouts, cancellation, typed errors. No `fetch()` in components.
- The operator's token is kept in `sessionStorage` (the tab's session), never `localStorage`; any 401 ends the session.
- Reads retry on network errors and 5xx only; writes never retry.
- No `dangerouslySetInnerHTML` (lint rule): user and agent data is rendered as text. The console's CSP allows scripts,
  fonts and images from its own origin only.
- Polling, never a pretend live socket: the admin API has no WebSocket or SSE. Polling pauses while the tab is hidden.
- A capability the backend does not offer is shown as "Not available in this backend version", never simulated.
- Every number says where it comes from: predictions carry SIMULATED, requests carry their execution mode
  (MOCK_PROVIDER, LIVE_PROVIDER, UNVERIFIED), and a check shows green only when the gateway answered ok.
- Destructive or money-moving actions (kill, revoke, suspend, policy changes, live lab runs, approvals) need an explicit
  confirmation; the server still decides, the console only hides what a role cannot do.
