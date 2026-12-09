# AgentVault console

The operator web app for the gateway's admin API. React + TypeScript + Vite + Tailwind, served by the gateway itself
(same origin) at `/dashboard`, `/monitor`, `/projects` and the other console routes. Every value on screen comes from
the admin API; see [FRONTEND_BACKEND_MAPPING.md](../FRONTEND_BACKEND_MAPPING.md) for which endpoint backs what.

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
npx vite build && ./e2e/seed-dev-gateway.sh && node e2e/console-smoke.cjs
```

## Rules this code follows

- One API client (`src/services/api/client.ts`): timeouts, cancellation, typed errors. No `fetch()` in components.
- The operator's token is kept in `sessionStorage` (the tab's session), never `localStorage`; any 401 ends the session.
- Reads retry on network errors and 5xx only; writes never retry.
- No `dangerouslySetInnerHTML` (lint rule): user and agent data is rendered as text. The console's CSP allows scripts,
  fonts and images from its own origin only.
- Polling, never a pretend live socket: the admin API has no WebSocket or SSE. Polling pauses while the tab is hidden.
- A capability the backend does not offer is shown as "Not available in this backend version", never simulated.
