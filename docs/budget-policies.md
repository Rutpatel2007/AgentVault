# Budget policies

A project's policy is stored in the database, changed through the admin API (`POST /admin/projects`,
`PATCH /admin/projects/{id}`, `PUT /admin/projects/{id}/budgets`) or the CLI, and every change is audited.
Clients cannot loosen it.

## Scopes and windows

Every request is reserved against every budget in its scope, in one transaction:

| Scope | Selected by | Project default |
|---|---|---|
| project | the key's project | `budget_usd`, `daily_budget_usd`, `monthly_budget_usd` |
| key | the API key | `key_daily_budget_usd`, `key_requests_per_minute` |
| agent | `X-DoW-Agent` | `agent_budget_usd` |
| run | `X-DoW-Run` (and all its ancestor runs) | `run_budget_usd`, `run_request_limit`, `run_child_limit` |

Each scope can have a lifetime (`total`) budget and fixed UTC `day` and `month` windows. Real losses are about rate:
a stolen key that normally spends about $180 a month ran up $82,314 in 48 hours
([The Register](https://www.theregister.com/2026/03/03/gemini_api_key_82314_dollar_charge/)). Individual rows are
changed with `PUT /admin/projects/{id}/budgets` (`scope_type`, `scope_key`, `period`, `limit_usd`, `request_limit`,
`child_limit`, `status: killed|active`).

## Project settings

| Setting | Effect |
|---|---|
| `allowed_models` | Models the project may use (and every model must have a price) |
| `default_max_output_tokens` / `max_output_tokens` | Injected when absent / hard cap (lowered, never forwarded above it) |
| `allow_clamp`, `min_output_tokens` | CLAMP: shrink `max_tokens` to what the budget can pay for, down to this floor |
| `downgrade_models` | Opt-in DOWNGRADE map, e.g. `{"gemini-2.5-pro": "gemini-2.5-flash"}` |
| `warn_at_pct` | WARN once a budget passes this percentage |
| `key_requests_per_minute` | THROTTLE per key |
| `require_run_id` | Refuse requests without `X-DoW-Run` |
| `key_daily_new_scopes` | New run or agent ids one key may create per day (stops id rotation) |
| `run_request_limit`, `run_child_limit` | Loop protection and fan-out cap per run |
| `approval_max_extension_usd`, `approval_ttl_s` | Enable HOLD approvals, with a hard maximum extension |
| `reasoning_effort`, `reasoning_reserve_tokens` | Forward this reasoning effort and reserve the hidden-reasoning budget |
| `twin_policy` | The Digital Twin policy runs must satisfy (see [Digital Twin](digital-twin.md)) |
| `provider_mode` | `provider` or `mock`; set at creation and immutable |

## What a reservation covers

The reservation is the worst case of the request: estimated input tokens (rounded up, no tokenizer) plus the capped
output, plus the reserved reasoning budget, at the model's price. Parameters whose cost the gateway cannot bound are
refused rather than forwarded: see [interventions](interventions.md).

## Example

```bash
python -m app.gateway.cli create-project --name prod-agents --budget-usd 200 --daily-budget-usd 20 \
    --key-daily-budget-usd 5 --run-budget-usd 1 --run-request-limit 50 --key-requests-per-minute 120 \
    --approval-max-extension-usd 10 --reasoning-effort low --with-key
```
