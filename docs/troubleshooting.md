# Troubleshooting

Every refusal returns `error.code`, a `message`, and an `error.dow` object with the `action`, the `scope` that
refused, the `observed` and `policy` values, and a `suggested_action`. Every response has `X-DoW-Request-Id`; an
operator can open it in the Security Lab or with `GET /admin/requests/{id}` to see the full lifecycle trace.

| Symptom | Cause | Fix |
|---|---|---|
| Startup fails with a list of configuration errors | `validate_settings` found problems | Fix each line; `python -m app.gateway.cli check-config` repeats the checks |
| `/health/ready` 503, `schema: at ..., expected ...` | Migrations not applied | `python -m app.gateway.cli migrate` (or `docker compose run --rm migrate`) |
| `/health/ready` 503, `reconciler: stalled` or `not running` | The reconciler loop stopped | Check the logs; restart the gateway |
| 503 `upstream_not_configured` | No `GEMINI_API_KEY` and the project is a provider-mode project | Set the key, or create the project with `--mock` |
| 401 `invalid_api_key` | Wrong, revoked or missing `dow_sk_` key | Issue a new key |
| 400 `model_not_priced` | No price for the model | Add it in `DOW_PRICING_FILE` (verify the provider's price) |
| 400 `unsupported_parameter` / `unpriced_tool` / `unpriced_content` | The request's cost cannot be bounded | Remove the parameter, tool or content part |
| 402 `budget_exceeded` | Worst case does not fit a budget | See `error.dow.scope`; raise that limit, lower `max_tokens`, or wait for the window |
| 402 `approval_pending` | HOLD | An operator approves in the Lab; `dow.call()` waits and retries |
| 403 `budget_killed` | Kill switch, or a rejected run | Reactivate with `PUT .../budgets status=active` (operator) |
| 409 `no_admissible_plan` / `run_plan_held` | No Digital Twin plan satisfies policy | An operator resolves the run ([Digital Twin](digital-twin.md#held-runs)) |
| 429 `rate_limited` | THROTTLE | Wait `Retry-After` |
| 429 `request_limit_exceeded` | Run request cap | The run is looping or the cap is too low |
| 429 `scope_limit_exceeded` | Too many new run or agent ids from one key today | Reuse run ids; raise `key_daily_new_scopes` |
| 429 on `/admin/login` | Login rate limit | Wait a minute; behind a proxy set `DOW_TRUST_PROXY_HEADERS=1` |
| Stream ends with `upstream_stream_incomplete` | Provider cut the stream without usage | Charged at the reservation, marked uncertain; correct from billing if needed |
| A charge is marked `uncertain` | Settlement without provider usage | [Ledger](ledger.md#settlement-without-provider-usage) |
| Docker build fails with SSL errors | TLS-inspecting proxy | Pass the CA as a build secret ([installation](installation.md)) |
