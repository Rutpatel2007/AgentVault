# Architecture

```
 agent / app ──OpenAI SDK or dow_sdk──▶  Denial of Wallet gateway  ──▶  provider (Gemini OpenAI-compatible API)
                                          │   (or the in-process mock for mock-mode projects)
                                          ├─ firewall: authenticate, policy, bound output, reserve
                                          ├─ ledger: budgets, reservations, request log, audit (Postgres)
                                          ├─ reconciler: expires stale reservations, every 60 s
                                          ├─ Digital Twin link: pre-run cost plans, fail-closed selection
                                          └─ admin API + Security Lab (/lab), operator sessions and roles
```

| Component | Code | Role |
|---|---|---|
| HTTP app | `backend/app/main.py`, `app/http_security.py` | App factory, security headers, body limits, login rate limit, redacted logs |
| Gateway router | `app/gateway/router.py` | `/v1/chat/completions`, `/v1/models`, `/v1/dow/*` (runs, approvals, run plans, requests, budget) |
| Firewall | `app/gateway/firewall.py` | Authorization decision and graduated interventions |
| Ledger | `app/gateway/ledger.py`, `app/gateway/db.py` | Atomic reservations, settlement, approvals, runs, audit |
| Metering | `app/gateway/metering.py` | Pricing in integer micro-USD, token estimates, usage extraction |
| Upstream | `app/gateway/upstream.py`, `backend/tools/mock_upstream.py` | Forwarding and streaming relay; the mock provider (in-process for mock-mode projects, or standalone) |
| Digital Twin | `twin_engine/` (engine), `app/gateway/twin_link.py` | Plans and predictions; the gateway decides which plan runs |
| Admin | `app/gateway/admin.py`, `app/gateway/operators.py` | Projects, keys, budgets, approvals, held runs, evidence |
| Security Lab | `app/gateway/lab.py`, `app/gateway/static/lab.html` | Operator console and mock attack scenarios |
| Health | `app/gateway/health.py` | `/health`, `/health/ready` |
| CLI | `app/gateway/cli.py` | Migrations, projects, keys, operators, evidence |
| SDK | `sdk/python/dow_sdk` | Scope propagation, typed errors, approval and plan waiting |

## Request path

1. **Authenticate** the `dow_sk_` project key (stored only as a SHA-256 hash; revocable). Bodies above
   `DOW_MAX_BODY_BYTES` (default 8 MB) are refused with 413 before they are parsed.
2. **Check policy**: project active, model allowed, model has a configured price (unknown models are
   refused), `n` and `max_tokens` valid.
   - **Only parameters whose cost can be bounded are forwarded.** Unknown parameters (`modalities`/`audio`,
     `service_tier`, `extra_body`/`google` thinking or cache config, `web_search_options`, ...) get 400
     `unsupported_parameter`; non-function tools (e.g. provider search grounding) get 400 `unpriced_tool`;
     audio/file message parts get 400 `unpriced_content`. Function tools, run by your own code, are allowed.
   - **Scope ids are validated** (1-128 chars of `[A-Za-z0-9._:/-]`). A **new** run or agent id is counted
     against the key's daily new-scope cap (`key_daily_new_scopes`), so rotating `X-DoW-Run` cannot mint a
     fresh run budget per request. `require_run_id` refuses requests without `X-DoW-Run`. Without it, a request
     with no run id is still bounded by the key, project and window budgets, but has no per-run limit.
   - **Reasoning policy** (`reasoning_effort` on the project): the gateway forwards that effort (clients may ask
     for less, not more) and reserves the matching hidden-reasoning budget (Gemini 2.5: low 1,024, medium 8,192,
     high 24,576 tokens, per Google's OpenAI-compatibility docs). Without a policy, requests to models that think
     by default carry a `reasoning_not_reserved` warning.
3. **Bound the output**: no `max_tokens`? the project default is injected. Above the project cap? It is
   lowered. Without this the worst case is unbounded.
4. **Reserve the worst case** (estimated input + capped output) atomically on every budget in scope:
   project, API key, agent (`X-DoW-Agent`) and run (`X-DoW-Run`). Each scope can have a lifetime
   budget and **daily / monthly windows** (fixed UTC windows), because real losses are about rate:
   a stolen key that normally spends ~$180/month ran up $82,314 in 48 hours
   ([The Register](https://www.theregister.com/2026/03/03/gemini_api_key_82314_dollar_charge/)), and METR
   reported having "no way ... to put a spending limit on keys"
   ([ITPro](https://www.itpro.com/security/cyber-attacks/hackers-ran-up-a-usd600-000-ai-bill-after-swiping-api-keys-says-metr-and-nobody-realized-for-weeks)).
   One conditional `UPDATE` per budget in one transaction, so concurrent requests cannot overspend.
   - If the worst case does not fit, the first **graduated intervention** applies: `max_tokens` is shrunk
     to what the budget can still pay for (`X-DoW-Intervention: max_tokens_clamped_to_budget`), as long as
     it stays above `min_output_tokens`. Otherwise the request is blocked.
5. **Forward** to the upstream. Streaming responses are relayed chunk by chunk and stopped mid-stream if
   - the output clearly exceeds the authorized cap (an upstream ignoring `max_tokens`),
   - an operator kills the project, agent or run budget (checked every second),
   - the client disconnects (the upstream connection is closed so generation stops).
6. **Reconcile**: the reservation is settled at the provider-reported cost and the difference is freed
   (see "Settlement without provider usage" for what happens when usage is missing). Billable output includes hidden reasoning tokens: Gemini's
   OpenAI-compatible layer leaves them out of `completion_tokens` and only counts them in `total_tokens`,
   so the gateway bills `max(completion_tokens, total_tokens - prompt_tokens)`. Any cost above the
   reservation is recorded per request as `overage_micros`. Upstream errors release it. If the gateway crashes, the
   reconciler charges expired reservations at their full amount (fail closed) and corrects them if the
   real cost arrives later.

Gemini analysis is never consulted on this path. It stays advisory-only.

## Data model

Money is stored as integer micro-USD (1 USD = 1,000,000), never floats. Main tables (Alembic migrations
`backend/migrations/versions/0001`-`0011`):

All tables carry a `dow_` prefix.

- `dow_projects` (policy, `provider_mode`, `twin_policy`), `dow_api_keys` (SHA-256 hashes only)
- `dow_budgets`: one row per scope (project, key, agent, run) and period (`total`, `day`, `month`, `minute`), with
  `limit`, `spent`, `reserved`, temporary `extension`, `status` (`active`, `killed`, `held`) and run lineage
- `dow_reservations` and `dow_requests` (one per request), `dow_request_events` (append-only lifecycle trace)
- `dow_approvals`, `dow_run_predictions` (Digital Twin plans, status `held`/`open`/`completed`/`rejected`)
- `dow_operators`, `dow_operator_sessions`, `dow_audit_events`, `dow_lab_runs`

The reservation is one conditional `UPDATE ... WHERE spent + reserved + amount <= limit + extension` per budget in
scope, in one transaction, in a fixed lock order. Concurrent requests therefore cannot overspend; property tests
(`tests/test_release_ledger_properties.py`) check the ledger invariants under random interleavings.
