# Multi-agent runs

`X-DoW-Parent-Run` (set automatically by `dow_sdk` for nested `dow.run()` blocks) fixes a run's parent when the run
is created. From then on:

- **Every request of a child run is also reserved and charged on each ancestor run's budget** (money only; an
  ancestor's request cap counts only its own requests). A parent's limit therefore bounds its whole subtree, and
  killing a parent run stops its descendants. This holds even when later requests omit the header: the lineage
  is read from the database, not trusted from the request.
- A run's parent cannot change (`400 run_parent_mismatch`), a run cannot be its own parent, runs nest at most 9
  levels (`400 run_lineage_invalid`), and `X-DoW-Parent-Run` needs `X-DoW-Run` (`400 parent_without_run`).
- **Fan-out cap**: `run_child_limit` (project default) or a run's own `child_limit` (`PUT .../budgets` with
  `scope_type: run`) bounds how many child runs one run may create (`429 run_child_limit_exceeded`). New parents and
  children also count against the key's `key_daily_new_scopes`.
- **Roll-up**: `GET /v1/dow/runs/{run_id}` (key auth, own project; `dow.run_summary()` in the SDK) and
  `GET /admin/projects/{id}/runs/{run_id}` (viewer) return the run tree computed from the persisted request log:
  each run's own spend and requests by agent, its children's spend, the subtree total, its budget, and
  `budget_matches_request_log` (the run budget's counter must equal the subtree total from the request log).
- Settlement, expiry, late settlement and corrections apply to ancestor rows too, in the same lock order as the
  reservation (a deadlock found by the Postgres concurrency test was fixed this way).

With the SDK, nesting does it:

```python
with dow.run("orchestrator"):
    with dow.run("worker-1"):           # X-DoW-Run: worker-1, X-DoW-Parent-Run: orchestrator
        client.chat.completions.create(...)
print(dow.run_summary("orchestrator")["subtree_spent_micros"])
```

`sdk/python/examples/parent_child_agents.py` runs four concurrent workers under a parent with `run_child_limit=3`:
three are contained in the parent's budget, the fourth is refused with `run_child_limit_exceeded`.
