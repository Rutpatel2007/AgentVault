# Acceptance test report

- Run: 2026-12-01T10:21:38.919324+00:00 (docker compose, clean volumes, DOW_ENV=production)
- Result: **30/30 steps passed**
- Provider: the built-in mock (mock-mode projects). These are MOCK_PROVIDER results, not live measurements.
- Command: `cd backend && python -m tools.acceptance`

| # | Step | Result | Seconds | Observed |
|---|---|---|---|---|
| 1 | Start the application from a clean deployment | pass | 7.85 | `{"clean_volumes": true, "ready_after_s": 2.1, "checks": {"database": "ok", "schema": "ok", "reconciler": "ok", "provider": "not configured (mock-mode projects only)"}, "version": "1.0.0-rc1"}` |
| 2 | Create or initialize an administrator securely | pass | 0.05 | `{"bootstrap_admin": "created at startup from generated secret", "wrong_password_status": 401}` |
| 3 | Sign in | pass | 0.05 | `{"signed_in_as": "acceptance-admin", "role": "admin", "unauthenticated_admin_status": 401}` |
| 4 | Create a project | pass | 0.03 | `{"project_id": "prj_329f5b6de8bb400f919de983", "provider_mode": "mock"}` |
| 5 | Create an API key | pass | 0.0 | `{"key_id": "key_fb1ce36356cf4676876c9433", "key_shown_once": true}` |
| 6 | Configure project and key budgets | pass | 0.06 | `{"project_total_usd": 1.0, "project_day_usd": 0.5, "key_day_usd": 0.25}` |
| 7 | Execute a legitimate LLM request through the gateway | pass | 0.09 | `{"request_id": "req_1c7b3ecf0f5c49088f497a29", "action": "ALLOW", "reserved_usd": 1.8e-05, "actual_usd": 9e-06}` |
| 8 | Verify authentication | pass | 0.02 | `{"no_key": 401, "wrong_key": 401, "legit_trace_authenticated": true}` |
| 9 | Verify reservation | pass | 0.02 | `{"reserved_micros": 18, "max_output_tokens": 40, "reserved_before_forwarding": true}` |
| 10 | Verify provider forwarding | pass | 0.01 | `{"forwarded_model": "gemini-2.5-flash-lite", "response_id": "chatcmpl-mock1796120507053", "provenance": "MOCK_PROVIDER"}` |
| 11 | Verify usage extraction | pass | 0.03 | `{"usage_source": "provider", "input_tokens": 9, "output_tokens": 20}` |
| 12 | Verify settlement | pass | 0.02 | `{"settlement": "completed", "charged_micros": 9, "recomputed_micros": 9, "released_micros": 9}` |
| 13 | Inspect the economic ledger | pass | 0.03 | `{"project_spent_usd": 9e-06, "reconciliation_consistent": true, "requests_in_log": 1}` |
| 14 | Run a controlled runaway agent | pass | 0.5 | `{"allowed": 6, "refused": 4}` |
| 15 | Observe economic intervention | pass | 0.0 | `{"code": "request_limit_exceeded", "status": 429, "action": "BLOCK", "scope": {"type": "run", "key": "runaway-1", "period": "total"}, "policy": {"request_limit": 6}}` |
| 16 | Verify blocked requests did not reach the provider | pass | 0.05 | `{"blocked": 4, "blocked_reaching_provider": 0, "blocked_charged_usd": 0}` |
| 17 | Run a parent-child agent execution | pass | 0.19 | `{"children": {"child-1": "run_child_limit_exceeded", "child-0": "ok", "child-2": "ok"}}` |
| 18 | Verify parent and child accounting | pass | 0.02 | `{"parent_own_usd": 5e-06, "children_usd": [1.1e-05, 1.1e-05], "subtree_usd": 2.7e-05, "budget_matches_request_log": true}` |
| 19 | Trigger a human approval | pass | 0.1 | `{"approval_id": "apr_1d066fead9ad4519af83a3ff", "status": 402, "action": "HOLD"}` |
| 20 | Approve it using an authenticated operator | pass | 1.75 | `{"decided_by": "acceptance-operator", "status": "approved"}` |
| 21 | Verify SDK retry | pass | 0.02 | `{"retry_status": 200, "retry_action": "ALLOW", "approval_decided_by": "acceptance-operator"}` |
| 22 | Run Digital Twin planning | pass | 0.44 | `{"plan": "Balanced Plan", "basis": "twin_recommended", "run_limit_usd": 0.051, "predicted_usd": 0.0272, "actual_usd": null}` |
| 23 | Verify no-admissible-plan fail-closed behaviour | pass | 0.1 | `{"registration": "no_admissible_plan", "request_in_held_run": "run_plan_held", "in_operator_queue": true, "resolved": "rejected by acceptance-operator"}` |
| 24 | Trigger a controlled provider failure | pass | 0.09 | `{"failures": [["ProviderError", "mock"], ["StreamInterrupted", "upstream_stream_incomplete"]]}` |
| 25 | Verify accounting recovery | pass | 0.03 | `{"provider_error_charged_usd": 0, "truncated_stream_charged": "full reservation (uncertain)", "held_reservations": 0, "reconciliation_consistent": true}` |
| 26 | Export an evidence package | pass | 0.05 | `{"bytes": 9480, "manifest_sha256": "5fb409e7c1fe06dc93f53a4d9622834f1d005be6d24d911416f4cae40c8f51b2"}` |
| 27 | Verify its hashes | pass | 0.18 | `{"verified_files": 8, "manifest_sha256_matches_header": true, "tampered_copy_detected": ["audit.jsonl: hash mismatch", "budgets.jsonl: hash mismatch"]}` |
| 28 | Inspect the audit trail | pass | 0.03 | `{"events": 13, "actions_checked": ["approval.approved", "budget.updated", "evidence.exported", "key.created", "project.created", "run.held_no_admissible_plan", "run.rejected"], "approval_actor": "acceptance-operator"}` |
| 29 | Restart the application | pass | 4.13 | `{"restarted": "db and gateway", "ready_after_s": 2.1}` |
| 30 | Verify that persistent data remains intact | pass | 0.17 | `{"ledger_identical": true, "session_still_valid": "acceptance-admin", "evidence_record_files_identical": 7, "api_key_still_works": true}` |
