# API reference

Generated from the OpenAPI schema of Denial of Wallet 1.0.0-rc1 by `backend/tools/gen_api_docs.py`. Do not edit by hand. A live, interactive version is served at `/docs` when `DOW_ENABLE_API_DOCS=1` (default in development).

Errors from `/v1/*` use the OpenAI shape `{"error": {message, type, code, param, dow: {...}}}`; `error.dow` carries `code`, `reason`, `action`, `scope`, `observed`, `policy`, `suggested_action`, `request_id` and, for HOLD, `approval_id` (see [troubleshooting.md](troubleshooting.md)). Admin errors use `{"detail": ...}`. Every response carries `X-Request-Id` and the security headers listed in [security.md](security.md).

## Gateway (OpenAI-compatible)

Authentication: API key (`Authorization: Bearer dow_sk_...`).

### `POST /v1/chat/completions`

Chat Completions

### `GET /v1/models`

List Models

## Runs, approvals and usage (API key)

Authentication: API key (`Authorization: Bearer dow_sk_...`).

### `GET /v1/dow/approvals/{approval_id}`

Lets a client (or the dow SDK) poll an approval its own project raised. Key-authenticated.

Parameters: `approval_id` (path)

### `GET /v1/dow/budget`

The calling key's project budgets and the key's own budgets: limit, spent, reserved, remaining (USD).

### `GET /v1/dow/requests/{request_id}`

The ledger record and lifecycle trace of one of the calling key's project's requests (SDK usage inspection). No prompts or completions are stored, so none are returned; other projects' ids are 404.

Parameters: `request_id` (path)

### `GET /v1/dow/run-plans/{run_id}`

The stored Digital Twin plan of a registered run, including whether it is held for an operator (status held -> open after approval, or rejected). Key-authenticated; own project only. The SDK polls it.

Parameters: `run_id` (path)

### `POST /v1/dow/runs`

Registers a run before its first request: the Digital Twin predicts its LLM cost and, with "enforce": true, the run's budget and request cap are derived from that prediction (x margin). Body: {"run_id", "task": {"description", "context_length", "complexity_level"}, "plan_name"?, "enforce"?, "margin"?}.

### `GET /v1/dow/runs/{run_id}`

Cost roll-up of a run and its child runs (own, children, subtree total, per agent), from the persisted request log. Key-authenticated; only runs of the key's own project.

Parameters: `run_id` (path)

### `POST /v1/dow/runs/{run_id}/complete`

Complete Run

Parameters: `run_id` (path)

## Operator authentication

Authentication: none (username + password).

### `POST /admin/login`

Login

Body: `username`: string (required); `password`: string (required); `totp`: string

### `POST /admin/logout`

Logout

### `GET /admin/me`

Me

### `GET /admin/operators`

List Operators

### `POST /admin/operators`

Create Operator

Body: `username`: string (required); `password`: string (required); `role`: string (required); `display_name`: string; `project_ids`: array

### `PATCH /admin/operators/{operator_id}`

Patch Operator

Parameters: `operator_id` (path)

Body: `role`: string; `disabled`: boolean; `password`: string; `mfa_reset`: boolean; `project_ids`: array

## Admin: projects, keys, budgets

Authentication: operator session (`Bearer dow_op_...`) or bootstrap token; role noted below.

### `DELETE /admin/keys/{key_id}`

Revoke Key

Parameters: `key_id` (path)

### `POST /admin/projects`

Create Project

Body: `require_run_id`: boolean; `key_daily_new_scopes`: integer; `key_requests_per_minute`: integer; `approval_max_extension_usd`: number; `approval_ttl_s`: integer; `warn_at_pct`: integer; `downgrade_models`: object; `reasoning_effort`: string; `reasoning_reserve_tokens`: integer; `run_child_limit`: integer; `twin_policy`: object; `name`: string (required); `provider_mode`: string; `budget_usd`: number; `allowed_models`: array; `default_max_output_tokens`: integer; `max_output_tokens`: integer; `allow_clamp`: boolean; `min_output_tokens`: integer; `agent_budget_usd`: number; `run_budget_usd`: number; `run_request_limit`: integer; `daily_budget_usd`: number; `monthly_budget_usd`: number; `key_daily_budget_usd`: number

### `GET /admin/projects`

List Projects

Parameters: `limit` (query)

### `PATCH /admin/projects/{project_id}`

Patch Project

Parameters: `project_id` (path)

Body: `require_run_id`: boolean; `key_daily_new_scopes`: integer; `key_requests_per_minute`: integer; `approval_max_extension_usd`: number; `approval_ttl_s`: integer; `warn_at_pct`: integer; `downgrade_models`: object; `reasoning_effort`: string; `reasoning_reserve_tokens`: integer; `run_child_limit`: integer; `twin_policy`: object; `status`: string; `allowed_models`: array; `default_max_output_tokens`: integer; `max_output_tokens`: integer; `allow_clamp`: boolean; `min_output_tokens`: integer; `agent_budget_usd`: number; `run_budget_usd`: number; `run_request_limit`: integer; `key_daily_budget_usd`: number

### `GET /admin/projects/{project_id}/approvals`

List Approvals

Parameters: `project_id` (path), `status` (query), `limit` (query)

### `GET /admin/projects/{project_id}/audit`

The project's audit events, newest first. action ending in '.' matches a prefix ('budget.'); page back with before_seq = the last event's seq.

Parameters: `project_id` (path), `limit` (query), `action` (query), `actor` (query), `since` (query), `until` (query), `before_seq` (query)

### `PUT /admin/projects/{project_id}/budgets`

Set Budget

Parameters: `project_id` (path)

Body: `scope_type`: string (required); `scope_key`: string; `period`: string; `limit_usd`: number; `clear_limit`: boolean; `request_limit`: integer; `child_limit`: integer; `status`: string

### `GET /admin/projects/{project_id}/evidence`

Evidence package (zip): requests with provenance, lifecycle traces, reservations, budgets, approvals, audit, Digital Twin predictions, reconciliation, and manifest.json with SHA-256 per file.

Parameters: `project_id` (path), `since` (query), `until` (query), `run_id` (query)

### `GET /admin/projects/{project_id}/held-runs`

Runs waiting for an operator because no Digital Twin plan was admissible.

Parameters: `project_id` (path)

### `POST /admin/projects/{project_id}/keys`

Create Key

Parameters: `project_id` (path)

Body: `name`: string

### `GET /admin/projects/{project_id}/keys`

The project's API keys, newest first. The plaintext key is shown only once, at creation; its hash is never returned. last_used_at is written at most once a minute.

Parameters: `project_id` (path)

### `GET /admin/projects/{project_id}/prediction-accuracy`

Prediction Accuracy

Parameters: `project_id` (path)

### `GET /admin/projects/{project_id}/reconciliation`

Reconciliation

Parameters: `project_id` (path)

### `GET /admin/projects/{project_id}/runs/{run_id}`

Run Tree

Parameters: `project_id` (path), `run_id` (path)

### `POST /admin/projects/{project_id}/runs/{run_id}/resolve`

Resolves a run the Digital Twin held (no admissible plan). approve_plan: the named plan must pass the gateway's hard checks NOW (priced, allowed model, its enforced budget fits the project's remaining money); an operator may accept a plan the twin's soft policy rejected (quality, risk, steps), and that override is audited. Its upper bound x margin becomes the run's budget. reject: the run's budget is killed.

Parameters: `project_id` (path), `run_id` (path)

Body: `decision`: string (required); `plan_name`: string; `note`: string

### `POST /admin/projects/{project_id}/twin/preview`

What POST /v1/dow/runs would predict and select for this task in this project right now, without registering a run, creating a budget or reserving anything. The same twin, calibration and gateway policy check are used. All figures are SIMULATED estimates of LLM cost through the gateway (tool costs are not observed).

Parameters: `project_id` (path)

Body: `task`: object (required); `plan_name`: string; `margin`: number

### `GET /admin/projects/{project_id}/twin/{run_id}`

Digital Twin live comparison for one registered run: the plans stored before execution, what the run has done so far (request log), and after completion the prediction error against the ledger.

Parameters: `project_id` (path), `run_id` (path)

### `GET /admin/projects/{project_id}/usage`

Project Usage

Parameters: `project_id` (path), `limit` (query), `run_id` (query)

## Admin: approvals, requests, reconciliation

Authentication: operator session (`Bearer dow_op_...`) or bootstrap token; role noted below.

### `GET /admin/approvals`

All Approvals

Parameters: `status` (query), `limit` (query)

### `POST /admin/approvals/{approval_id}/approve`

Approve

Parameters: `approval_id` (path)

### `POST /admin/approvals/{approval_id}/reject`

Reject

Parameters: `approval_id` (path)

### `GET /admin/monitor`

The most recent requests (all projects, or one), newest first, straight from the request log. Filters: agent_id, run_id, model (requested or forwarded), decision, status. since: requests created or completed after it (incremental polling picks up settlements); before: created before it (paging back). Each row carries `action`, its stage on the intervention ladder, derived from its stored decision and reasons.

Parameters: `project_id` (query), `limit` (query), `since` (query), `before` (query), `agent_id` (query), `run_id` (query), `model` (query), `decision` (query), `status` (query)

### `POST /admin/reconcile`

Reconcile

### `GET /admin/requests/{request_id}`

One request's ledger record with its lifecycle trace, uncertainty and provider evidence.

Parameters: `request_id` (path)

### `POST /admin/requests/{request_id}/correct`

Late reconciliation: replace an uncertain charge with the provider's authoritative figure. Give either actual_usd, or input_tokens + output_tokens (priced at the request's model).

Parameters: `request_id` (path)

Body: `actual_usd`: number; `input_tokens`: integer; `output_tokens`: integer; `source`: string (required); `note`: string

## Security Lab

Authentication: operator session (`Bearer dow_op_...`) or bootstrap token; role noted below.

### `GET /admin/lab/runs`

Lab Runs List

Parameters: `limit` (query)

### `GET /admin/lab/runs/{run_id}`

Lab Run Detail

Parameters: `run_id` (path)

### `GET /admin/lab/scenarios`

Lab Scenarios

### `POST /admin/lab/scenarios/{name}/run`

Runs a scenario: real requests through the gateway against mock-mode lab projects. A live run (the Runaway Research Agent only) needs the admin role, DOW_LAB_ALLOW_LIVE=1, a live upstream with a key, confirm_paid=true and max_usd <= 0.05; it is audited as a paid-run approval.

Parameters: `name` (path)

## Health

Authentication: none.

### `GET /health`

Health

### `GET /health/ready`

Ready

## Other

- `GET /admin/audit`
- `GET /admin/audit/verify`
- `GET /admin/held-runs`
- `POST /admin/mfa/enable`
- `POST /admin/mfa/setup`
- `GET /admin/notifications`
- `GET /admin/notifications/channels`
- `POST /admin/notifications/channels`
- `DELETE /admin/notifications/channels/{channel_id}`
- `PATCH /admin/notifications/channels/{channel_id}`
- `POST /admin/notifications/channels/{channel_id}/test`
- `GET /admin/spend`
