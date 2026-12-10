# Frontend ↔ backend mapping (Phase 0 audit)

> **Status (2026-12-10):** all ten console pages are built on the endpoints below (see `frontend/README.md` for the
> page-to-endpoint table). G1 to G5 were added to the backend; G6 to G10 are still open and the console shows them as
> "Not available in this backend version" (own session list, cross-project pages for project-scoped operators) or
> works around them only with existing endpoints (project list money comes from one `/usage` call per project).

Audited on 2026-12-09 against branch `claude/project-thread-7a47ln` (commit `471ec74`, PR 1). That branch is ahead of `main` (`14d4e2e`) by phases 1 to 4 of the enterprise roadmap, so it is the source of truth here.

Every endpoint below was taken from the FastAPI app itself (`app.openapi()` on `backend/app/main.py`) and read in the code (`backend/app/gateway/admin.py`, `router.py`, `health.py`, `metrics.py`). Nothing here is assumed. Where the frontend needs something the backend does not have, it is listed under **Gaps** with the smallest addition that would close it. No backend code was changed in Phase 0.

## 1. What exists today

| Area | What is there | Where |
|---|---|---|
| Backend | FastAPI, one process: OpenAI-compatible gateway (`/v1`), admin API (`/admin`), health (`/health`), Prometheus (`/metrics`), Security Lab page (`/lab`) | `backend/app/main.py` |
| Storage | SQLAlchemy Core, Postgres or SQLite, Alembic migrations, money in integer micro-USD | `backend/app/gateway/db.py`, `backend/migrations` |
| Frontend: Security Lab | One static HTML file, vanilla JS, no build step, 8+ tabs (Gateway Monitor, Attack Lab, Failure Demonstration, Human Approval, Digital Twin, Economic Ledger, Evidence & Audit, Runaway Research Agent, Notifications). Reads only `/admin` endpoints. Bearer token in `sessionStorage`. | `backend/app/gateway/static/lab.html` (63 KB), served at `/lab` with its own CSP |
| Frontend: legacy | Hackathon dashboard (`/`, `/app`, `/static`), unauthenticated API (`/agents`, `/events`, `/usage`, `/digital-twin`, `/dashboard`, ...). Mounted only with `DOW_ENABLE_LEGACY_API=1`, refused in production. | `1st_trial/`, `backend/app/api/` |
| Frontend framework | **None.** No `package.json`, no Node toolchain anywhere in the repo, Docker image or CI. | — |
| OpenAPI | `/docs`, `/redoc`, `/openapi.json`, on by default outside production (`DOW_ENABLE_API_DOCS`). Generated reference in `docs/api-reference.md`, checked in CI. | `app/gateway/config.py` |
| Live transport | **No WebSocket or SSE for the admin API.** SSE exists only as the relay of a streamed chat completion on `/v1/chat/completions`. The Lab polls `/admin/monitor` every 2 s. | `router.py` |

## 2. Authentication model (what the frontend must follow)

* **Operators** log in with `POST /admin/login` (username, password, optional TOTP). The response carries a bearer token `dow_op_...` shown once. The token is sent as `Authorization: Bearer ...`. Only its SHA-256 is stored server-side. It expires after 8 h (`DOW_OPERATOR_SESSION_TTL_S`). Five failed logins lock the account for 15 min. Login is rate-limited per client.
* **No cookies.** There is no cookie session, so there is no CSRF surface today, and the frontend has to hold the token itself. The existing Lab keeps it in `sessionStorage` (cleared when the tab closes). That is the model to keep. It is not `localStorage`.
* **Roles** (`operators.py`): `viewer` reads. `operator` adds approvals, kill switch (budget status), key revocation and reconcile. `admin` adds projects, keys, limits, policy, charge corrections, operators and notification channels. Plus `mfa_setup`, a session that can only enrol a second factor (when `DOW_REQUIRE_MFA` is on, which is the production default).
* **Project scope**: an operator can be limited to a list of projects (`project_ids`). Such an operator gets **404** (not 403) on anything outside their projects, **including every cross-project route** (`/admin/monitor`, `/admin/approvals`, `/admin/held-runs`, `/admin/lab/*`). Only `GET /admin/projects` is filtered for them.
* **Bootstrap token** `DOW_ADMIN_TOKEN`: break-glass admin, turned off automatically once an admin operator exists (unless `DOW_ADMIN_TOKEN_AFTER_SETUP=1`). `/admin/logout` refuses it (400), so the UI must just forget it.
* **Project API keys** (`dow_sk_...`) authenticate `/v1/*`. They belong to the applications being protected. **The console must never hold one**, so every `/v1/dow/*` endpoint is out of reach for the UI by design.
* `GET /admin/me` returns `{name, role, auth_method, operator_id, project_ids}`. This drives what the UI shows. The server still enforces every check, and a 403 is audited as `auth.denied`.

## 3. Endpoint mapping

Auth column: **V** = viewer or higher, **O** = operator or higher, **A** = admin, **S** = any valid session, **K** = project API key, **—** = none. "Scoped" means a project-scoped operator gets 404.

Status: **Ready** = usable as is. **Partial** = usable but something the page needs is missing (see the Gaps section). **Missing** = no backend support. **Out of scope** = exists, but the console must not call it.

### Session and identity (login, top bar, Settings → Profile/Security)

| Frontend feature | Backend endpoint | Method | Auth | Request schema | Response schema | Status |
|---|---|---|---|---|---|---|
| Sign in | `/admin/login` | POST | — (rate-limited) | `{username, password, totp?}` | `{token, session_id, expires_at, username, role, mfa_enabled, note}`. Errors: 401 `invalid_login` or `mfa_required`, 429 `locked` | Ready |
| Sign in with bootstrap token | (any `/admin` call with the token) | — | token | — | — | Ready |
| Current user, role, scope | `/admin/me` | GET | S | — | `{name, role, auth_method, operator_id, project_ids}` | Ready |
| Sign out | `/admin/logout` | POST | S (session only) | — | `{logged_out: true}`. 400 for the bootstrap token | Ready |
| Enrol TOTP | `/admin/mfa/setup` | POST | S | — | secret and otpauth URI (shown once) | Ready |
| Confirm TOTP | `/admin/mfa/enable` | POST | S | `{code}` | enabled state | Ready |
| List my sessions / revoke other sessions | — | — | — | — | — | **Missing** (G7) |
| Change my own password | `/admin/operators/{id}` is admin-only | PATCH | A | — | — | **Missing for non-admins** (G7) |

### Gateway health and environment (top bar)

| Frontend feature | Backend endpoint | Method | Auth | Request schema | Response schema | Status |
|---|---|---|---|---|---|---|
| Liveness | `/health` | GET | — | — | `{status, service, version}` | Ready |
| Health badge and environment indicator | `/health/ready` | GET | — | — | 200 or 503 with `{status: ready\|not_ready, checks: {database, schema, reconciler, provider}, environment, execution_mode}` | Ready |
| Prometheus metrics (decisions, upstream outcomes, settlements, latency histograms, held reservations, pending approvals) | `/metrics` | GET | separate scrape token (`DOW_METRICS_TOKEN`) | — | Prometheus text | **Out of scope**: the scrape token must not go to a browser. The ops dashboard lives in `deploy/observability` (Grafana) |

### Projects (`/projects`)

| Frontend feature | Backend endpoint | Method | Auth | Request schema | Response schema | Status |
|---|---|---|---|---|---|---|
| Project list | `/admin/projects?limit=` | GET | V (filtered for scoped operators) | — | `{projects: [{id, name, status, provider_mode, created_at}]}` | **Partial**: no budget, spend or request count in the list. Call `/usage` per project, or add G8 |
| Create project | `/admin/projects` | POST | A | `ProjectIn`: `name`, `provider_mode` (`provider`\|`mock`, fixed at creation), `budget_usd`, `daily_budget_usd`, `monthly_budget_usd`, `agent_budget_usd`, `run_budget_usd`, `run_request_limit`, `key_daily_budget_usd`, `allowed_models[]`, `default_max_output_tokens`, `max_output_tokens`, `allow_clamp`, `min_output_tokens`, plus the policy fields below | project view (all columns, `*_micros` as `*_usd`) | Ready |
| Project detail (settings, budgets, recent requests) | `/admin/projects/{id}/usage?limit=&run_id=` | GET | V | — | `{project, budgets: [BudgetView], requests: [RequestView]}` (requests newest first, max 500) | Ready |
| Edit settings, suspend or reactivate project | `/admin/projects/{id}` | PATCH | A | `ProjectPatch`: `status` (`active`\|`suspended`), `allowed_models`, token limits, `allow_clamp`, `agent_budget_usd`, `run_budget_usd`, `run_request_limit`, `key_daily_budget_usd`, policy fields | project view | Ready |
| Policy fields (on create and patch) | same two | | A | `require_run_id`, `key_daily_new_scopes`, `key_requests_per_minute`, `approval_max_extension_usd`, `approval_ttl_s`, `warn_at_pct`, `downgrade_models{}`, `reasoning_effort`, `reasoning_reserve_tokens`, `run_child_limit`, `twin_policy{}` | | Ready |
| Create API key (shown once) | `/admin/projects/{id}/keys` | POST | A | `{name}` | `{id, project_id, name, key_prefix, created_at, ..., api_key, note}`. **`api_key` is the only time the plaintext exists** | Ready |
| List API keys (name, prefix, created, last used, revoked) | `/admin/projects/{id}/keys` | GET | V | — | `{keys: [{id, project_id, name, key_prefix, created_at, last_used_at, revoked_at, status}]}`. Never the hash or the key | Ready (added, G1) |
| Revoke key | `/admin/keys/{key_id}` | DELETE | O | — | `{revoked}`. 404 if already revoked | Ready |
| Project spend analytics over time | `/admin/spend?project_id=` | GET | V | see Overview | | Ready (added, G2) |
| Reconciliation (reserved vs settled, by status and usage source) | `/admin/projects/{id}/reconciliation` | GET | V | — | counts and sums by `status` and `usage_source` (`*_usd`) | Ready |

### Budgets and policies (`/budgets`)

| Frontend feature | Backend endpoint | Method | Auth | Request schema | Response schema | Status |
|---|---|---|---|---|---|---|
| Budget rows (project, key, agent, run; total/day/month/minute) | `/admin/projects/{id}/usage` → `budgets` | GET | V | — | `BudgetView`: `{id, scope_type, scope_key, parent_key, period, window_start, limit_usd, spent_usd, reserved_usd, remaining_usd, request_limit, request_count, status, child_count, child_limit, extension_usd, extension_expires_at, extension_approval_id}` | Ready (see note N1) |
| Set or clear a limit, request cap or child cap | `/admin/projects/{id}/budgets` | PUT | A (limits) | `BudgetIn`: `{scope_type: project\|key\|agent\|run, scope_key, period: total\|day\|month\|minute, limit_usd?, clear_limit?, request_limit?, child_limit?}` | `BudgetView` | Ready |
| Kill switch / reactivate a scope | same | PUT | **O** (status only) | `{scope_type, scope_key, period, status: killed\|active}` | `BudgetView`. 409 for a held run (use resolve) | Ready |
| Hierarchy Project → Agent / Key → Run → Child run | `usage.budgets[].parent_key` + `/admin/projects/{id}/runs/{run_id}` | GET | V | — | run tree: own, children, subtree totals, per-agent roll-up, from the request log, with the run budget counter as a cross-check | Ready (one tree per run; there is no "list runs" endpoint, so runs come from budget rows) |
| Enforcement ladder settings | project fields above: `warn_at_pct` (WARN), `key_requests_per_minute` (THROTTLE), `allow_clamp` + `min_output_tokens` (CLAMP), `downgrade_models` (DOWNGRADE), `approval_ttl_s` + `approval_max_extension_usd` (HOLD); BLOCK is always on | PATCH | A | | | Ready. The ladder text comes from `firewall.py`'s docstring and `docs/budget-policies.md`. Nothing is invented |
| Reasoning reserve and cap | `reasoning_effort`, `reasoning_reserve_tokens` | PATCH | A | | | Ready |
| Pricing enforcement and unpriced-request handling | not configurable. Unpriced models or parameters always BLOCK (fail closed). The price table is a server file (`DOW_PRICING_FILE`) | — | — | — | — | Display-only. **No endpoint lists the price table or allowed models** (G9) |

### Overview (`/dashboard`)

| Frontend feature | Backend endpoint | Method | Auth | Request schema | Response schema | Status |
|---|---|---|---|---|---|---|
| Total spend, budget utilisation | project `total` budget rows from `/usage` (one call per project) | GET | V | — | `spent_usd`, `reserved_usd`, `limit_usd`, `remaining_usd` | Ready (lifetime totals only) |
| Total requests, requests blocked, active agents **for a time period** with comparison to the previous period | `/admin/spend?since=&until=&bucket=&project_id=&agent_id=&provider_mode=` (call twice for the previous period) | GET | V (scoped operators: their projects only) | — | `{since, until, bucket, series: [{t, requests, forwarded, in_flight, errors, actions{ALLOW..BLOCK}, reserved_usd, settled_usd, *_micros}], totals: {... , active_agents, models, usage_sources}}` | Ready (added, G2) |
| Spend over time, request volume, reserved vs settled chart (1 h / 24 h / 7 d / 30 d / custom) | `/admin/spend` with `bucket=minute\|hour\|day` (at most 2000 buckets) | GET | V | — | as above | Ready (added, G2) |
| Recent activity | `/admin/monitor?limit=` | GET | V, scoped: 404 | `project_id?` | see Live Monitor | Ready (unscoped operators only) |
| Pending approvals | `/admin/approvals?status=pending` | GET | V, scoped: 404 | — | `{approvals: [ApprovalView + requested_by{run_id, parent_run_id, agent_id, model}, projected_usd]}` | Ready |
| Held runs | `/admin/held-runs` | GET | V, scoped: 404 | — | `{held_runs: [{project_id, run_id, status, created_at, task, selection, plans}]}` | Ready |
| Agents near their limit | derived from `BudgetView` (`remaining_usd`, `limit_usd`) and the project's `warn_at_pct` | GET | V | | | Ready (uses the real threshold) |
| Estimated savings from interventions | — | — | — | — | — | **Not shown.** No defensible calculation exists for production traffic: a blocked request's cost is unknown because it never ran. The Lab's protected-vs-unprotected figures apply to lab scenarios only |

### Live Monitor (`/monitor`)

| Frontend feature | Backend endpoint | Method | Auth | Request schema | Response schema | Status |
|---|---|---|---|---|---|---|
| Request stream | `/admin/monitor?project_id=&limit=` (≤500, newest first) | GET | V, scoped: 404 | — | `{requests: [EvidenceRecord + overhead_ms]}`. `EvidenceRecord`: `request_id, created_at, completed_at, gateway{version,commit,instance}, execution_mode, provenance, project_id, api_key{id,fingerprint}, scope{run_id,parent_run_id,agent_id}, decision{decision,intervention,reasons,approval_id}, reservation{reserved_micros,est_input_tokens,max_output_tokens}, provider{forwarded,contacted,upstream_status,response_id,requested_model,forwarded_model,served_model,stream}, usage{source,input_tokens,output_tokens,provider_usage,provenance}, pricing{...}, cost{actual_micros,overage_micros}, settlement{status,uncertainty}` | Ready (G3 added `since`, `before`, `agent_id`, `run_id`, `model`, `decision`, `status`, a per-row `action` and `server_time`). Still polling |
| Lifecycle (in flight → settled) | `settlement.status` changes between polls (`in_flight`, `completed`, `blocked`, ...) | GET | V | | | Ready via polling. It is labelled as polling, never as "live socket" |
| Latency | `completed_at − created_at` (end to end), `overhead_ms` (gateway's own) | | | | | Ready |
| Request detail drawer | `/admin/requests/{request_id}` | GET | V (scoped to owning project) | — | `{request: full row with *_usd, evidence: EvidenceRecord, trace: [{seq, stage, at, data}]}`. Stages include POLICY_EVALUATED, RESERVATION_CREATED, BLOCKED/HELD, settlement | Ready |
| Filters: agent, model, status, enforcement action, time range | `/admin/monitor` query parameters | GET | V | | | Ready (added, G3; ladder stage filtering by `decision` server-side and `action` client-side) |

Enforcement action is stored as `decision` (`ALLOW`, `HOLD` or `BLOCK`), plus `intervention` (comma list such as `WARN,CLAMP,DOWNGRADE`), plus `reasons[].action`. THROTTLE is stored as `decision=BLOCK` with a reason whose `action` is `THROTTLE` and whose code is `rate_limited`. The UI derives the ladder stage from these three fields. It does not invent a field.

### Agents (`/agents`)

| Frontend feature | Backend endpoint | Method | Auth | Request schema | Response schema | Status |
|---|---|---|---|---|---|---|
| Agent list with budget, spend, request count | `/usage` → `budgets` where `scope_type=agent` (a `total` row is created for every agent the gateway has seen) | GET | V | — | `BudgetView` | Ready (per project) |
| Last activity, request history | `/admin/monitor?project_id=&agent_id=` | GET | V, scoped: 404 | | | Ready (added, G3) |
| Agent spend history chart | `/admin/spend?project_id=&agent_id=` | GET | V | | | Ready (added, G2) |
| Agent budget | `PUT /admin/projects/{id}/budgets` `{scope_type: agent, scope_key: <agent>}` | PUT | A | | | Ready |
| Create agent | — | — | — | — | — | **Not a gap.** Agents are created by traffic (the `X-DoW-Agent` header). The UI explains this instead of offering a fake "Create agent" button |
| Parent/child | Agents have no hierarchy. Runs do (`X-DoW-Parent-Run` → `parent_key`, run tree) | | | | | Shown under runs |

### Approvals (Overview, Alerts, Budgets)

| Frontend feature | Backend endpoint | Method | Auth | Request schema | Response schema | Status |
|---|---|---|---|---|---|---|
| Project approvals (any status) | `/admin/projects/{id}/approvals?status=&limit=` | GET | V | — | `{approvals: [ApprovalView]}` | Ready |
| Approve with amount and TTL | `/admin/approvals/{id}/approve` | POST | O | `{amount_usd?, ttl_s?, note?}` | ApprovalView + `decided_by_role`, `decided_by_auth`. Errors 409 `not_pending`/`expired`, 400 `above_hard_max` | Ready |
| Reject | `/admin/approvals/{id}/reject` | POST | O | `{note?}` | same | Ready |
| Resolve a held run (approve a plan or reject) | `/admin/projects/{id}/runs/{run_id}/resolve` | POST | O | `{decision: approve_plan\|reject, plan_name?, note?}` | run view | Ready |

### Digital Twin (`/digital-twin`)

| Frontend feature | Backend endpoint | Method | Auth | Request schema | Response schema | Status |
|---|---|---|---|---|---|---|
| Submit a task and see three plans before running | `/v1/dow/runs` (registers a run) | POST | **K** | `{run_id, task{description, context_length, complexity_level}, plan_name?, enforce?, margin?}` | run view with `plans[]` (Cost Optimized, Balanced, Quality Optimized), `selection`, `predicted_usd`, `range_usd`, `expected_llm_calls`; or 409 `no_admissible_plan` | **Out of scope** for the console (needs a project key, and it creates a run). Use the preview below |
| Preview the plans for a task without running it | `/admin/projects/{id}/twin/preview` | POST | O | `{task{description, context_length?, complexity_level?: simple\|medium\|complex}, plan_name?, margin?}` | `{provenance: SIMULATED, stored: false, held, selected_plan, selection, plans[], project_remaining_usd, enforced_run_limit_usd, enforced_run_request_limit, twin_policy_enforced, explanation, note}`. Writes nothing | Ready (added, G5) |
| Plans of a registered run, before/during/after | `/admin/projects/{id}/twin/{run_id}` | GET | V | — | stored plans (assumptions: llm_calls, input/output tokens, retries, steps, tool_calls; predicted/lower/upper; quality_score; risk_score; twin_policy verdict; gateway_policy fit), progress from the request log, and the error after completion | Ready |
| Prediction accuracy | `/admin/projects/{id}/prediction-accuracy` | GET | V | — | `{completed_runs, sufficient_data, mape_pct, mean_abs_error_usd, median_abs_error_usd, underestimation_rate, range_coverage, actual_over_predicted, runs_with_zero_spend, note, runs[]}` | Ready. It states itself when there are fewer than 20 runs |
| Held runs | `/admin/projects/{id}/held-runs`, `/admin/held-runs` | GET | V | — | held runs with plans | Ready |

The labels "Economy / Balanced / Quality" in the brief map to the engine's real plan names `Cost Optimized Plan`, `Balanced Plan` and `Quality Optimized Plan` (`1st_trial/engine/planner.py`). The UI uses the real names.

### Security Lab (`/security-lab`)

| Frontend feature | Backend endpoint | Method | Auth | Request schema | Response schema | Status |
|---|---|---|---|---|---|---|
| Scenario catalogue (12 attacks, 7 intervention demos, failure recovery, approval retry, Runaway Research Agent, twin comparison) | `/admin/lab/scenarios` | GET | V, scoped: 404 | — | `{scenarios: [{name, title, kind, description, expected, policy, source, requests, unprotected_run, live_capable}], live_disabled_reason}` | Ready |
| Run a scenario (mock provider) | `/admin/lab/scenarios/{name}/run` | POST | O | `{wait?}` | lab run (id, status, summary, log...) | Ready |
| Run the live (paid) Runaway Research Agent | same | POST | **A**, plus `DOW_LAB_ALLOW_LIVE=1`, a live upstream with a key, `confirm_paid=true` and `max_usd ≤ 0.05` | `{live: true, confirm_paid: true, max_usd}` | lab run. Audited as `lab.paid_run_approved` | Ready. Explicit confirmation is enforced by the server, not just the UI |
| Run history and result | `/admin/lab/runs?limit=`, `/admin/lab/runs/{id}` | GET | V | — | runs with protected vs unprotected project ids, summary, log | Ready |

### Audit and evidence (`/audit`)

| Frontend feature | Backend endpoint | Method | Auth | Request schema | Response schema | Status |
|---|---|---|---|---|---|---|
| Project audit log | `/admin/projects/{id}/audit?limit=` (≤1000) | GET | V | — | `{events: [{id, project_id, actor, action, target, details, created_at, actor_id, actor_role, auth_method, seq, prev_hash, hash}]}` | Ready (G4 added `action` (exact, or prefix ending in `.`), `actor`, `since`, `until`, `before_seq` and `next_before_seq`) |
| Whole audit log, including events with no project (logins, operator changes, channel changes, reconcile, retention purge) | `/admin/audit?project_id=&no_project=&action=&actor=&since=&until=&before_seq=&limit=` | GET | A | — | `{events: [...], next_before_seq}` | Ready (added, G4) |
| Verify audit hash chain | `/admin/audit/verify` | GET | A | — | `{ok, ...}`. `ok=false` names the first changed or removed event | Ready. A green state is shown only for `ok: true` from this call |
| Export evidence package | `/admin/projects/{id}/evidence?since=&until=&run_id=` | GET | V | — | ZIP download, header `X-DoW-Manifest-SHA256`. The export is audited | Ready |
| Verify an evidence package | offline only: `manifest.json` with SHA-256 per file, check described in `docs/security.md` / `docs/ledger.md` | — | — | — | — | **Missing as an API.** The UI can verify the hashes in the browser (Web Crypto) against the package's own manifest and must say exactly that: it checks integrity, not authenticity, unless the audit HMAC key is involved |
| Correct a charge (late reconciliation) | `/admin/requests/{id}/correct` | POST | A | `{actual_usd? \| input_tokens+output_tokens, source, note?}` | `{previous_usd, actual_usd, delta_usd, ...}` | Ready |
| Run the reconciler now | `/admin/reconcile` | POST | O | — | `{expired_reservations_charged}` | Ready |

### Alerts and notifications (`/alerts`)

| Frontend feature | Backend endpoint | Method | Auth | Request schema | Response schema | Status |
|---|---|---|---|---|---|---|
| Channels (Slack, signed webhook) | `/admin/notifications/channels` | GET, POST | A | POST `{name, kind: webhook\|slack, url, project_id?, events?}` | `{channels: [...], events: [approval.requested, run.held, request.blocked, request.throttled, budget.warning, request.overage, test]}`. Private destinations are refused | Ready |
| Enable or disable a channel, change its events | `/admin/notifications/channels/{id}` | PATCH | A | `{enabled?, events?}` | channel | Ready |
| Delete a channel | same | DELETE | A | — | `{deleted}` | Ready |
| Send a test | `/admin/notifications/channels/{id}/test` | POST | A | — | delivery result | Ready |
| Alert feed (what was sent, status, attempts, errors) | `/admin/notifications?channel_id=&limit=` | GET | **A** | — | `{notifications: [...]}` | Ready for admins. **Viewers and operators have no alert feed** (G6) |
| Gateway health changes over time | — | — | — | — | — | **Missing**. Only the current `/health/ready` state is known. The history belongs in Prometheus alert rules (`deploy/observability`), not the console |

### Settings (`/settings`)

| Frontend feature | Backend endpoint | Method | Auth | Request schema | Response schema | Status |
|---|---|---|---|---|---|---|
| Operators: list, create, change role, disable, reset MFA, set project scope, set password | `/admin/operators`, `/admin/operators/{id}` | GET, POST, PATCH | A | `OperatorIn {username, password, role, display_name?, project_ids?}`; `OperatorPatch {role?, disabled?, password?, mfa_reset?, project_ids?}` | operator views (no hashes) | Ready |
| Gateway configuration (upstream, environment, limits) | `/health/ready` gives environment, execution mode and whether a provider is configured | GET | — | | | Read-only and minimal by design. Config lives in environment variables, and no endpoint exposes it, on purpose |

### Endpoints the console must not use

| Endpoint | Why |
|---|---|
| `/v1/chat/completions`, `/v1/models`, `/v1/dow/*` | They need a project API key (`dow_sk_`). Those belong to the protected application, never to the browser |
| `/metrics` | Its scrape token is an infrastructure secret |
| Legacy `/agents`, `/events`, `/usage`, `/digital-twin`, `/dashboard`, `/attacks`, `/risk`, `/policy`, `/simulation` | Unauthenticated, off by default, refused in production. One route used to call Gemini outside the firewall |

### Data notes

* **N1. Utilisation must use `remaining_usd`.** The admin `BudgetView` reports the raw `spent_usd` and `limit_usd` counters, and a granted approval shows separately as `extension_usd`. `remaining_usd` is computed with the effective limit and the current window (`Ledger.remaining`). For `day`, `month` and `minute` rows whose window has rolled over without traffic, the raw `spent_usd` can be stale until the next request. Utilisation = `(effective limit − remaining) / effective limit`, where effective limit = `limit_usd + extension_usd`.
* **N2. Money is integer micro-USD in storage.** Admin views give USD floats rounded to 6 decimals. The evidence record keeps `*_micros`. The UI formats from micros where it has them.
* **N3. Lab projects are ordinary projects** named `[LAB] ...` with `provider_mode=mock`. The Overview must separate them from production projects, or exclude them by default, or lab traffic will inflate real totals. The UI filters on `provider_mode`. It never filters on the name.
* **N4. Provenance labels** (`MOCK_PROVIDER`, `LIVE_PROVIDER`, `DERIVED`, `SIMULATED`, `UNVERIFIED`) come from `evidence.py`, and the current Lab shows them on every value. The new UI keeps them. This is how "simulated vs actual" stays honest.
* **N5. Naming.** The backend still calls itself "Denial of Wallet" (OpenAPI title, `/health` service name, `X-DoW-*` headers, `dow_sk_` and `dow_op_` prefixes). The console can say AgentVault. Renaming wire-level names would break existing clients and the SDK, and it is not proposed.

## 4. Gaps and the smallest safe backend additions

G1 to G5 were approved by RUT on 2026-12-09 and are implemented in `backend/app/gateway/console_api.py` (with the monitor and project-audit filters in `admin.py`), tested in `backend/tests/test_console_api.py`. G6 to G10 are not implemented.

All of these are read-only or follow existing patterns. None of them touches the firewall, the ledger's reservation or settlement logic, or the schema, except where noted. Each would get tests next to the existing ones, a regenerated `docs/api-reference.md` and an entry in `CHANGELOG.md`.

| # | Need | Proposed addition | Role | Schema change | Priority |
|---|---|---|---|---|---|
| G1 | List a project's API keys | `GET /admin/projects/{id}/keys` → `[{id, name, key_prefix, created_at, last_used_at, revoked_at}]`. It never returns `key_hash` | V | none | Must have (Projects page) |
| G2 | Spend and volume over time; KPIs for a period with comparison | `GET /admin/spend?project_id=&agent_id=&since=&until=&bucket=hour\|day` → buckets of `{t, requests, allowed, blocked, held, interventions, reserved_usd, settled_usd}`, aggregated in SQL from `dow_requests`. Bucket count capped | V (scoped operators get only their projects) | none (index `ix_dow_requests_project_created` already exists, migration 0001) | Must have (Overview, Agents, Projects) |
| G3 | Incremental polling and server-side filters | Add optional query params to `GET /admin/monitor`: `since` (created_at or completed_at after), `before` (cursor), `agent_id`, `run_id`, `model`, `decision`, `status`. Same rows and shape | V | none | Must have (Live Monitor) |
| G4 | Full audit trail with filters | `GET /admin/audit?project_id=&action=&actor=&since=&until=&before_seq=&limit=` (admin; includes events with no project) and the same filters on the existing project route | A (global), V (project) | none | Must have (Audit page) |
| G5 | "Simulate before execution" from the console | `POST /admin/projects/{id}/twin/preview` with the same `task` body as `/v1/dow/runs`. It returns the three plans, the selection, and the twin and gateway policy verdicts, and it **writes nothing** (no run, no budget). It reuses `twin_link.predict`, `calibrate`, `gateway_policy_check` and `select_plan` unchanged | O | none | Must have (Digital Twin page) |
| G6 | Alert feed for non-admins | Either open `GET /admin/notifications` to viewers (its rows already carry no URL or secret: id, channel, project, event, status, attempts, last_error, times), or build the feed from approvals, held runs and blocked requests, which viewers can already read. **Recommendation: the second, no backend change** | — | none | Should have |
| G7 | Own sessions and own password | `GET /admin/me/sessions`, `DELETE /admin/me/sessions/{id}`, `POST /admin/me/password` (needs the current password, audited, revokes the other sessions) | S | none | Nice to have. Until then the page says "Not available in this backend version" |
| G8 | Project list with money in one call | Add the project's `total` budget row (limit, spent, reserved, remaining) and the request count to `GET /admin/projects` | V | none | Nice to have (avoids N+1 `/usage` calls) |
| G9 | Show allowed models and prices | `GET /admin/pricing` → the active price table (version, model, per-1M prices, effective dates). It is public information with no secrets | V | none | Nice to have (Budgets page, Downgrade picker) |
| G10 | Project-scoped operators on cross-project pages | Let `/admin/monitor`, `/admin/approvals`, `/admin/held-runs` and `/admin/lab/runs` filter to the caller's projects instead of answering 404. This touches `require_role` (`_SCOPED_LISTS`), so it needs its own security tests | V | none | Should have. Until then those pages show a permission state for scoped operators |

## 5. Proposed frontend architecture

* **Stack**: React 19 + TypeScript + Vite + Tailwind CSS + shadcn/ui (Radix primitives, copied into the repo, not a runtime dependency) + Lucide + Recharts + TanStack Query (caching, polling, cancellation, retries only for GETs) + React Router. There is no existing framework to extend. `lab.html` is 63 KB of hand-written JS and should not grow into a 10-page app.
* **Location**: a new top-level `frontend/` folder, with the structure from the brief (`app/`, `components/`, `pages/`, `services/api`, `hooks/`, `types/`, `utils/`). One typed API client (`services/api/client.ts`). Response types are written from this mapping and checked against `/openapi.json` in CI, since most admin responses are untyped dicts in FastAPI.
* **Serving**: same origin, from the existing FastAPI process. `vite build` output is copied into the image by a Node build stage in the `Dockerfile`, so the runtime image stays Python-only. FastAPI serves `/assets/*` plus an SPA fallback for exactly the console routes (`/login`, `/dashboard`, `/monitor`, `/projects`, `/agents`, `/budgets`, `/digital-twin`, `/security-lab`, `/audit`, `/alerts`, `/settings`). `/` redirects to `/dashboard` instead of `/lab`. Same origin means no CORS change and no token handed across origins.
* **CSP for the console**: `script-src 'self'` (no `unsafe-inline`, stricter than the Lab), `connect-src 'self'`, `frame-ancestors 'none'`, `base-uri 'none'`. Recharts and Radix set inline `style` attributes, so the console needs `style-src 'self' 'unsafe-inline'` (style only, not script), which is the same as the Lab today.
* **Session**: the bearer token in `sessionStorage` (as the Lab does), read through one auth module and never logged. A 401 sends the user to `/login`. `mfa_required` shows the TOTP step, and an `mfa_setup` role shows only enrolment. A 403 or a scoped 404 shows a permission state. Role-based hiding uses `/admin/me`, but the server stays the authority.
* **Live data**: REST polling through TanStack Query, 2 to 5 s on the Monitor and 15 to 30 s elsewhere. Polling pauses when the tab is hidden, there is one in-flight request per query, the "last updated" time is shown, and the data is marked stale after failures. The UI labels it "polling every N s", never "live socket".
* **Security Lab**: rebuilt as a console page on the **same** `/admin/lab/*` endpoints (one engine, no second lab). `/lab` stays as it is until the new page reaches parity and RUT signs off, and then it becomes a redirect. Iframing `/lab` is not possible (`frame-ancestors 'none'`) and would not match the design system anyway.
* **Tooling and CI**: add a `frontend` CI job (`npm ci`, `tsc --noEmit`, `eslint`, `vitest`, `vite build`) and a Playwright smoke test against the real backend in mock mode (the same recipe as the existing Lab browser check). The existing jobs are not touched. Dependencies are pinned with a lockfile, and `npm audit` runs in CI.

## 6. Security and deployment concerns

1. **XSS is the main risk** for a bearer token in `sessionStorage`. Mitigations: React's escaping (no `dangerouslySetInnerHTML`), a strict script CSP, and rendering every user-controlled string as text (project, agent and run names, approval notes, task descriptions, audit details). The alternative, an `HttpOnly` cookie session, would be a backend auth change and needs CSRF protection. It is not proposed now.
2. **Key display**: the plaintext `api_key` lives only in component state for the "copy it now" dialog, and is cleared when the dialog closes. It is never cached by TanStack Query and never logged.
3. **Scoped operators** currently get 404 on Monitor, Approvals, Held runs and the Lab (G10). The UI must not hide this as "no data".
4. **Lab traffic in totals** (N3): filter by `provider_mode`.
5. **Docker**: adding a Node build stage makes the image build need npm registry access (the CI proxy and CA pattern already exists for pip). The runtime image does not change apart from static files.
6. **Digital Twin plan models are fixed in the engine** (`gemini-2.5-flash-lite`, `gemini-2.5-flash`, `gemini-3.1-pro` in `1st_trial/engine/planner.py`). Phase 1 found that `gemini-2.5-flash-lite` returns 404 for new Gemini keys, so a twin plan can name a model the configured provider cannot serve. The UI shows the gateway policy verdict the backend computes. It does not add its own.
7. **`/health/ready` is unauthenticated**, which is intended for load balancers. It reveals the environment name and whether a provider is configured. That was already accepted in the security review, and the console only reads it.
8. **Unbounded lists**: `/usage` returns every budget row of a project (one per run ever seen). Projects with many runs will make the Budgets page slow. G2 and G3 help, and budget-row paging may be needed later.

## 7. Test baseline (Phase 0)

Full backend suite on this branch before any change, SQLite: **317 passed, 0 failed** (`python -m pytest -q`, 1 min 48 s, 2026-12-09). Phase 0 changed no code.
