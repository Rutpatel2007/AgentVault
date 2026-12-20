# Changelog

All notable changes to Denial of Wallet. Versions follow semantic versioning; the gateway reports its version at
`GET /health` and in every evidence package.

## Unreleased

### Cloud deployment
- `render.yaml` Blueprint and [docs/cloud-deploy.md](docs/cloud-deploy.md): the same image as a Render web service
  with HTTPS on `*.onrender.com`, PostgreSQL on Neon, migrations at startup, generated first-admin password and audit
  key. Free plans for trials; `starter` for always-on.
- `backend/tools/check_deployment.py`: read-only outside check of a deployment (TLS, readiness, security headers,
  private endpoints, console and Security Lab). Standard library only.
- Security: behind a proxy (`DOW_TRUST_PROXY_HEADERS=1`) the login rate limit now takes the client address from the
  right of `X-Forwarded-For` (`DOW_TRUSTED_PROXY_HOPS`, default 1). It used to take the leftmost entry, which the
  client controls behind proxies that append to the header, so a client could get a fresh rate-limit bucket for
  every attempt.
- `DOW_PUBLIC_URL` falls back to `RENDER_EXTERNAL_URL`, and the commit recorded in evidence to `RENDER_GIT_COMMIT`.

### Several LLM providers at once
- `DOW_PROVIDERS=openai,anthropic,...` enables provider presets (Gemini, OpenAI, Anthropic, Groq, DeepSeek, Mistral,
  xAI, OpenRouter, Together, Ollama), each with its own key; each request goes to the provider that serves its model.
  Without it, nothing changes.
- Catalog prices for 20 models of OpenAI, Anthropic, Groq, DeepSeek, Mistral and xAI, checked 2026-12-11 on each
  provider's pricing page, with long-context tiers; a `DOW_PRICING_FILE` entry wins and may name its `provider`.
- OpenAI always receives `max_completion_tokens` (its reasoning models refuse `max_tokens`). A budget downgrade never
  crosses providers. An unpriced model is refused with 400 even when its upstream has no key.
- `tools/provider_check.py` (and `tools/test_provider.ps1` on Windows) tests one provider with your key for at most
  $0.05; `tools/start_gateway_providers.ps1` starts the gateway with several providers. See docs/providers.md.

### AgentVault console (Phases 2 to 6 of the frontend)
- Every console page is now built on the real admin API (no sample data): Overview (settled spend, requests,
  refusals and active agents with a previous-period comparison, spend and requests-by-outcome charts with table views,
  budget utilisation, enforcement actions, recent requests, items needing attention), Live Monitor (incremental polling
  with `since`, interval, pause, stale indicator, server-side filters, older pages, request drawer with the lifecycle
  trace), Projects (create, suspend with typed confirmation, API keys shown once, revoke, policy, reconciliation),
  Agents (budgets, spend chart, recent requests, kill switch), Budgets & Policies (hierarchy with run trees, limits,
  kill switch, the seven-stage ladder and its policy form with a change review), Digital Twin (preview of the three
  plans, marked SIMULATED; prediction accuracy; before/during/after per run), Security Lab (catalogue, mock runs,
  protected versus unprotected results, live runs only for admins after confirming a test budget of at most $0.05),
  Audit & Evidence (global and project audit with filters and paging, chain verification, evidence export, in-browser
  package verification and audit cross-check), Alerts (approve or reject approvals, resolve held runs, refused
  requests, Slack and webhook channels, delivery log) and Settings (operator management).
- Pages load on demand; charts load only with the pages that use them.
- `frontend/e2e/demo-gateway.sh` runs a throwaway gateway against the mock upstream (`DOW_EXECUTION_MODE=mock`) and
  sends real traffic through it; `e2e/console-pages.cjs` tests every page in a browser at three screen sizes.

### AgentVault console (Phase 1 of the frontend)
- New React console in `frontend/`, served by the gateway at `/dashboard` and the other console routes with its own
  strict CSP (scripts, fonts and images from its own origin only). Sign-in with password, TOTP code or the bootstrap
  token; forced two-factor enrolment when required; sign-out revokes the session; any 401 ends the session.
- App shell: collapsible sidebar, mobile drawer, project switcher (mock-mode projects hidden by default), gateway
  readiness and environment from `/health/ready`, and a notification centre with real pending approvals and held runs.
- `/` redirects to `/dashboard` when the console is built, and to `/lab` otherwise. The Docker image builds the console
  in a Node stage; the runtime image stays Python only. CI has a new console job (types, lint, tests, build, audit).

### Console API (frontend groundwork)
- Read-only admin endpoints for the AgentVault console, from the Phase 0 audit
  ([docs/frontend-backend-mapping.md](docs/frontend-backend-mapping.md)): `GET /admin/projects/{id}/keys` (key metadata, never
  the hash), `GET /admin/spend` (volume, ladder actions, reserved and settled money per time bucket, from the request
  log), `GET /admin/audit` (admin; whole log with filters and paging), and `POST /admin/projects/{id}/twin/preview`
  (the Digital Twin's plans for a task; stores nothing).
- `GET /admin/monitor` takes `since`, `before`, `agent_id`, `run_id`, `model`, `decision` and `status`, returns
  `server_time`, and gives each row its ladder `action`. `GET /admin/projects/{id}/audit` takes `action`, `actor`,
  `since`, `until` and `before_seq`.

### Live validation (Phase 1)
- Validated against the real Gemini API on `gemini-3.5-flash-lite` (2026-12-08): all seven safe checks, the stress
  check, and every charge re-computed exactly from the provider's usage. See [docs/gemini.md](docs/gemini.md).
- Dated price changes (`price_changes`), prices for Gemini 3.5 Flash Lite, 3.6 Flash and 3.8 Flash. Gemini's
  list-wrapped error bodies are handled.

### Security (Phase 2)
- Operator two-factor login (TOTP), required in production. The bootstrap token switches off once an admin exists.
- Tamper-evident audit log (hash chain, optional HMAC key), `GET /admin/audit/verify` and `cli audit-verify`.
- Per-project operator scope. A threat model ([docs/threat-model.md](docs/threat-model.md)) and
  [SECURITY.md](SECURITY.md).

### Production operations (Phase 3)
- `GET /metrics` (Prometheus, bearer token, off by default). Eleven alert rules and a Grafana dashboard in
  `deploy/observability`, with a runbook in [docs/operations.md](docs/operations.md).
- HTTPS overlay with automatic certificates (Caddy), daily backups with retention, and a backup and restore rehearsal
  that CI runs after every acceptance test.
- Multi-replica load test (`tools/load_test.py`, [report](docs/reports/load-test-2026-12-08.md)).
- Fixed: bursts across several replicas could exhaust Postgres connections, so requests were refused (fail closed).
  The pool is now bounded (`DOW_DB_POOL_SIZE`, `DOW_DB_MAX_OVERFLOW`, `DOW_DB_POOL_TIMEOUT_S`) and compose raises
  `max_connections`.
- Fixed: a request whose log could not be written left its reservation held until expiry; it is now released at once.
- An API key's `last_used_at` is written at most once a minute. Writing it on every request made all traffic on one
  key wait for the same row lock.
- Opt-in weekly live validation workflow (`.github/workflows/live-validation.yml`). A step-by-step production guide
  ([docs/production.md](docs/production.md)).

### Product (Phase 4)
- Notifications to Slack and signed webhooks for approval requests, held runs, blocked requests, budget warnings and
  overages. They use an outbox with retries, collapse repeats, refuse private destinations by default, and have a
  Notifications tab in the console. See [docs/notifications.md](docs/notifications.md).
- Release workflow: on a version tag, the full CI, then a multi-architecture image on GitHub Container Registry with an
  SBOM and a signed build-provenance attestation, plus the SDK wheel on a GitHub Release (PyPI is optional). CI
  builds and checks the SDK package. See [docs/releasing.md](docs/releasing.md).
- Retention: `cli purge --trace-days N --notification-days N` (dry run unless `--yes`, audit-logged).
- An evaluation guide for organizations: a pilot plan, security questionnaire answers and the gaps
  ([docs/enterprise.md](docs/enterprise.md)).

## 1.0.0-rc1 (2026-12-01)

First release candidate. The Phase 4 Runtime Economic Firewall, hardened and packaged. Every result in this release
is from the built-in mock provider (`MOCK_PROVIDER`); nothing has been validated against a live provider yet (see
[docs/live-validation.md](docs/live-validation.md)).

### Changed (behaviour)

- **Digital Twin fails closed** for projects with a configured `twin_policy`: if no plan is admissible the run is held
  (409 `no_admissible_plan`, action HOLD) and every request in it is refused until an operator approves a plan or
  rejects the run. A client-requested plan that is not admissible is never silently replaced. Projects **without** a
  `twin_policy` get the engine's thresholds as advice only and run the cheapest admissible plan
  (`cheapest_admissible_no_twin_policy`); see [docs/digital-twin.md](docs/digital-twin.md).
- The legacy hackathon API and its direct-to-Gemini route are off by default (`DOW_ENABLE_LEGACY_API`); the gateway's
  `/v1/chat/completions` is the only route that can reach a provider.
- Admin routes answer 401 with `WWW-Authenticate: Bearer` whenever credentials are missing or invalid (previously
  503 when `DOW_ADMIN_TOKEN` was unset, which revealed the configuration).
- `stream` must be a JSON boolean (400 otherwise).
- `benchmark.run_phase4` refuses to write into any frozen results folder (now including `results/phase4`); its
  default output is `results/phase4_rerun`.

### Added

- Configuration validation at startup with clear errors; `DOW_ENV=production` defaults (docs off, security headers,
  CORS only for configured origins, JSON logs with credential redaction, admin body limit, login rate limit).
- Health endpoints: `/health` and `/health/ready` (database, schema, reconciler, provider mode).
- Migration `0011_twin_fail_closed`; tested rollback of one revision and forward again.
- Docker image (non-root, no secrets baked in), compose stack with Postgres 16, restart policies, log rotation,
  development and production env templates, `DOW_ENV_FILE` to choose the env file.
- Held-run decisions: `GET /admin/projects/{id}/held-runs`, approve-plan and reject, in the API and the Lab.
- Python SDK 1.0.0rc1: typed errors (`AuthenticationError`, `BudgetExceeded`, `PolicyViolation`, `RateLimited`,
  `ApprovalPending`, `ApprovalTimeout`, `ApprovalRejected`, `RunHeld`, `GatewayUnavailable`, `ProviderError`,
  `StreamInterrupted`), streaming helper, `dow.last` usage inspection,
  `wait_for_plan`, rate-limit retry, no swallowed errors; nine runnable examples that work against mock projects.
- Documentation set under `docs/` (quickstart to API reference; the API reference is generated and checked in CI).
- Security Lab with eight sections (Live Gateway Monitor, Attack Laboratory, Failure Demonstration, Human Approval,
  Digital Twin, Economic Ledger, Evidence and Audit, Runaway Research Agent), provenance labels, loading, empty and
  error states, usable at phone width.
- Gemini live validation harness (`python -m tools.live_validation`): preflight, printed plan, two confirmations,
  a hard dollar ceiling that holds even if the provider reports unexpected usage, safe scenarios by default,
  reasoning and stress scenarios opt-in, redacted report and evidence package, `pending` report without a key.
- Executable 30-step acceptance test on a clean Docker deployment (`python -m tools.acceptance`).
- Release benchmark (`python -m benchmark.run_final`) reporting each metric with its calculation and denominator.
- Security regression tests (`tests/test_release_security.py`), a test-suite network guard (tests can only open
  loopback sockets), and a release security review ([docs/security-review.md](docs/security-review.md)).
- CI: lint (ruff), type check (mypy), dependency audit (pip-audit), generated-docs check, engine tests, backend tests
  on SQLite and Postgres, migration tests, security regression tests, SDK install on Python 3.9 and 3.13, Lab script
  check, Docker build and the acceptance test. No job can make a paid provider call.

### Fixed

- A developer's `.env` could leak into the test suite (`DOW_DOTENV=0`).
- Dependency pins with known vulnerabilities (certifi, urllib3, multidict, pyasn1, PyJWT) upgraded.
- Lab run failures could lose the error message in a deferred closure.

### Frozen

- Historical benchmark results in `backend/benchmark/results/phase2_baseline`, `phase2_rerun_phase3_code`, `phase3`
  and `phase4` are unchanged and only read.

## 0.4.0 (Phase 4)

Run hierarchy and parent roll-up, operator accounts and roles, evidence packages, the first Security Lab, Digital
Twin linkage to run budgets. See the docs/ history and `backend/benchmark/results/phase4`.
