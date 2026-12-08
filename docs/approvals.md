# Approvals (HOLD)

When a budget refuses a request and the project allows approvals, the gateway opens one approval request
per budget window (later refusals join it and increase `blocked_requests`). An operator approves or rejects:

```bash
TOKEN=$(curl -s -X POST $GW/admin/login -d '{"username": "alice", "password": "..."}' | jq -r .token)
curl -X POST $GW/admin/approvals/apr_.../approve -H "Authorization: Bearer $TOKEN" \
     -d '{"amount_usd": 2, "ttl_s": 3600, "note": "launch day"}'
```

- The extension applies to **exactly one budget row** (the one that refused) and never to other scopes.
- It is capped by the project's hard maximum (`approval_max_extension_usd`, active extensions included),
  expires after `ttl_s` and never outlives the budget window (a daily extension ends at UTC midnight).
- An approval can be decided once. An expired approval request, or one whose window has rolled, cannot be
  approved; the next blocked request raises a new one.
- Every request, decision and expiry is in the audit log (`GET /admin/projects/{id}/audit`).
- **The gateway cannot pause an HTTP request.** A held request is refused; the client waits and retries.
  `dow_sdk`'s `dow.call()` polls `GET /v1/dow/approvals/{id}` (key-authenticated, own project only) and retries
  once after approval. Code that does not wait simply sees a 402.
- Deciding needs the `operator` role. The decision and the audit record carry the authenticated operator
  (name, operator id, role, auth method), the scope, the amount, the expiry and the time.

With the SDK:

```python
out = dow.call(lambda: client.chat.completions.create(...), wait_s=900, poll_s=5)  # raises ApprovalRejected / ApprovalTimeout
```

See `sdk/python/examples/approval_retry.py`. Held **runs** (no admissible Digital Twin plan) are a separate,
run-level decision: see [Digital Twin](digital-twin.md#held-runs).
