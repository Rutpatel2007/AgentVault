# Interventions

| Action | When | Client sees |
| --- | --- | --- |
| ALLOW | worst case fits every budget | 200 |
| WARN | allowed, but a budget passed `warn_at_pct`, or reasoning is not reserved | 200 + `X-DoW-Warning` |
| THROTTLE | the key used its `key_requests_per_minute` | 429 `rate_limited` + `Retry-After` |
| CLAMP | `max_tokens` lowered to what the budget can pay for (>= `min_output_tokens`) | 200 + `X-DoW-Intervention` |
| DOWNGRADE | opt-in `downgrade_models` map, when clamping is not possible | 200, response from the cheaper model |
| HOLD | budget exhausted and the project has `approval_max_extension_usd` | 402 `approval_pending` + `X-DoW-Approval-Id` |
| BLOCK | anything else that does not fit, or a kill switch | 402 / 403 / 429 |

`X-DoW-Action` carries the action on every response. Every decision is logged with structured reasons:
`code`, `message`, `action`, `trigger`, `scope` (type, key, period), `observed` values, `policy` values,
`by` (`automated` or the operator) and `at`. Refusals return the same object in `error.dow`, with a
`suggested_action`, and never include keys or provider credentials.

## What is refused before forwarding

Only parameters whose cost can be bounded are forwarded. Unknown parameters (`modalities`/`audio`, `service_tier`,
`extra_body`/`google` thinking or cache configuration, `web_search_options`, ...) get 400 `unsupported_parameter`;
non-function tools (for example provider search grounding) get 400 `unpriced_tool`; audio and file message parts get
400 `unpriced_content`. Function tools, run by your own code, are allowed. A refused request never reaches the
provider and costs $0.

## Responses

| Status | `error.code` | Meaning |
| --- | --- | --- |
| 401 | `invalid_api_key` | Missing, wrong or revoked key |
| 400 | `model_not_priced` / `invalid_request` | Unknown model price or bad request |
| 400 | `unsupported_parameter` / `unpriced_tool` / `unpriced_content` | Cost of the request cannot be bounded |
| 400 | `invalid_scope_id` / `run_id_required` / `reasoning_above_policy` | Scope or reasoning policy |
| 402 | `budget_exceeded` | Worst-case cost does not fit a budget in scope |
| 402 | `approval_pending` | HOLD: an approval request is open (`X-DoW-Approval-Id`) |
| 403 | `model_not_allowed` / `budget_killed` / `project_suspended` | Policy refusal or kill switch |
| 413 | `request_too_large` | Body above `DOW_MAX_BODY_BYTES` |
| 429 | `request_limit_exceeded` | Run request cap reached (loop protection) |
| 429 | `scope_limit_exceeded` | Key created too many new run/agent ids today |
| 429 | `rate_limited` | THROTTLE: per-key requests per minute (`Retry-After`) |
| 502 / 503 | `upstream_*` / `firewall_unavailable` | Provider or ledger failure (fails closed) |

A stream that is cut off ends with `data: {"error": {"code": "stream_cut_off", ...}}` then `data: [DONE]`;
the OpenAI SDK raises `APIError` on it.

Headers on every response: `X-DoW-Request-Id`, `X-DoW-Decision`, `X-DoW-Action`, `X-DoW-Intervention`, `X-DoW-Warning`,
`X-DoW-Max-Output-Tokens`, `X-DoW-Reserved-USD`, `X-DoW-Remaining-USD`, `X-DoW-Overhead-Ms`, and
`X-DoW-Actual-USD` and `X-DoW-Usage-Source` on non-streaming responses. A stream that the provider breaks ends
with an `upstream_stream_error` or `upstream_stream_incomplete` error event, then `data: [DONE]`.

Run-level codes: 409 `no_admissible_plan` (run registration held by the Digital Twin) and 409 `run_plan_held`
(a request in a held run); 403 `budget_killed` for a request in a rejected run.

See [approvals](approvals.md) for HOLD, [ledger](ledger.md) for how charges settle.
