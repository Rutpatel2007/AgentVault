# Python SDK (`dow_sdk`)

`sdk/python` is a thin client for the gateway. It works alongside the OpenAI SDK: your code keeps calling
`client.chat.completions.create`, and the SDK adds scope ids, typed errors, usage inspection and waiting for
approvals or run plans. Version 1.0.0rc1, Python 3.9+, depends on `httpx` (and `openai` for `dow.openai()`).

```bash
pip install -e "sdk/python[openai]"
```

```python
import os
from dow_sdk import DoW, BudgetExceeded

dow = DoW(os.environ.get("DOW_BASE_URL", "http://localhost:8000"), os.environ["DOW_API_KEY"])
client = dow.openai()                                    # an ordinary OpenAI client (max_retries=0)
with dow.run("report-42", task={"description": "weekly report", "complexity_level": "medium"}, enforce=True):
    with dow.agent("researcher"):
        client.chat.completions.create(model="gemini-2.5-flash-lite", max_tokens=200,
                                       messages=[{"role": "user", "content": "..."}])
print(dow.last.action, dow.last.actual_usd, dow.last.usage_source)
```

## What it provides

| Feature | API |
|---|---|
| Scope propagation | `with dow.run(run_id, task=..., enforce=...)`, `with dow.agent(name)`. Ids live in `contextvars`, so they follow the code path, including `asyncio` tasks created inside the block; nested runs set `X-DoW-Parent-Run`. Threads you start yourself need `contextvars.copy_context()`. |
| Plain calls | `dow.chat(**body)`, `dow.stream(**body)` (yields chunks; raises `StreamInterrupted` on a gateway or provider stream error) |
| Usage inspection | `dow.last` (`CallInfo`: request id, decision, action, interventions, warnings, reserved, actual and remaining USD, usage source, max output tokens, approval id, overhead); `dow.request(id)` (record and lifecycle trace); `dow.budget()` (project and key budgets, `provider_mode`) |
| Approvals | `dow.call(fn)` waits for an operator to approve a HOLD, then retries once; `retry_rate_limited=True` also waits out THROTTLE. `dow.approval_status(id)`, `dow.wait_for_approval(id)` |
| Digital Twin | `dow.register_run(...)`, `dow.run_plan(run_id)`, `dow.wait_for_plan(run_id)` (for held runs), `dow.complete_run(run_id)`, `dow.run_summary(run_id)` |
| Errors | `DoW.as_error(exc)` converts an OpenAI `APIStatusError` into a typed error |

`dow.run()` completes the run when the block exits. If completion fails, the error is raised (unless the block itself
raised, in which case that error wins). Errors are never swallowed.

## Typed errors

All are subclasses of `DoWError` with `status`, `code`, `message`, `action`, `reason`, `scope`, `observed`, `policy`,
`suggested_action`, `approval_id`, `retry_after_s`.

| Class | Raised for |
|---|---|
| `AuthenticationError` | 401, invalid or revoked key |
| `BudgetExceeded` | `budget_exceeded`, `budget_killed`, request and scope caps |
| `ApprovalPending` / `ApprovalTimeout` / `ApprovalRejected` | HOLD: open, not decided in time, rejected |
| `RateLimited` | THROTTLE (`retry_after_s` set) |
| `PolicyViolation` | unpriced or unsupported parameters, tools or content, model not allowed, invalid scope ids |
| `RunHeld` | `no_admissible_plan`, `run_plan_held`, `run_rejected` |
| `GatewayUnavailable` | `firewall_unavailable`, `upstream_not_configured` (fail closed) |
| `ProviderError` | provider unreachable, provider error, broken stream |
| `StreamInterrupted` | an error event inside a stream |

## Examples

All examples read `DOW_BASE_URL` and `DOW_API_KEY`, print the provenance of their results (`MOCK_PROVIDER` on a
mock-mode project, `LIVE_PROVIDER` otherwise), and are run end to end against the gateway on mock projects by
`backend/tests/test_sdk_examples.py` and `backend/tests/test_release_sdk.py`.

| Example | Shows |
|---|---|
| `simple_app.py` | One call, then a refused unbounded parameter (`unsupported_parameter`) |
| `streaming.py` | Streaming settled from provider usage, and a truncated stream reported as `upstream_stream_incomplete` |
| `budget_exhaustion.py` | Calls until the budget refuses; the refused request never reaches the provider |
| `approval_retry.py` | HOLD, an operator approval, one retry |
| `parent_child_agents.py` | Concurrent child runs contained by the parent's budget and fan-out cap |
| `runaway_agent.py` | A looping agent stopped by the run request cap; refusals cost $0; other agents unaffected |
| `twin_planning.py` | Digital Twin plan, execution, predicted vs actual, and a held task released by an operator (the hold needs a project `twin_policy`; see digital-twin.md) |
| `research_agent.py` | A research agent with sub-agents and the run roll-up |
| `multi_step_agent.py`, `tool_agent.py` | Multi-step and function-tool agents |

```bash
export DOW_BASE_URL=http://127.0.0.1:8000 DOW_API_KEY=dow_sk_...
python sdk/python/examples/runaway_agent.py
```

`approval_retry.py` and `twin_planning.py` wait for an operator: approve in the Security Lab or with the admin API while
they run. Not included: LangChain or LlamaIndex adapters. Frameworks that accept an OpenAI client or an `httpx` client
can use `dow.openai()` or `dow.http_client`.
