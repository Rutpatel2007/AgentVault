# Release security review (1.0.0-rc1)

This is an internal engineering review done while preparing the release, on 2026-12-01. It is **not** a formal
security audit, a penetration test or a certification, and it should not be described as one. It records what was
checked, how, what was found and fixed, and what risk remains. Every check below is backed by an automated test that
runs in CI (mock provider only), so a regression fails the build.

Method: read the code paths for each area, probe the running app (in-process, SQLite and Postgres) with hostile
inputs, turn every finding and every previously untested check into a test, then run dependency, lint and type
checks. New tests from this review are in `backend/tests/test_release_security.py`.

## Findings fixed in this review

| # | Area | Finding | Fix | Test |
|---|---|---|---|---|
| 1 | Admin endpoints | Without credentials, admin routes answered 503 when `DOW_ADMIN_TOKEN` was unset and 401 when set, revealing the deployment's configuration (found by the acceptance test) | Always 401 with `WWW-Authenticate: Bearer`; the variable name is never echoed | `test_gateway.py::test_admin_api_requires_token_and_manages_projects`, `test_every_admin_route_requires_credentials` |
| 2 | Request parsing | `stream` accepted any truthy value (`"yes"`, `1`) and forwarded it unchanged, so the gateway and the provider could disagree about whether a response streams; the two paths settle differently | Only a JSON boolean is accepted; anything else is 400 before the provider | `test_stream_must_be_a_json_boolean` |
| 3 | Dependencies | `pip-audit` reported 25 known vulnerabilities in certifi, urllib3, multidict, pyasn1 and PyJWT (all transitive; the gateway does not use PyJWT itself) | Pinned fixed versions; `pip-audit -r requirements.txt` reports none | CI `pip-audit` job |
| 4 | Error handling | A Security Lab failure handler read the exception inside a deferred closure (flagged by lint); it worked only because the closure ran inside the `except` block | Message captured before the closure | ruff (F821) in CI |

## Areas checked

| Area | What was checked | Result | Tests |
|---|---|---|---|
| Authentication bypass | Every `/v1` route (enumerated from the app, not listed by hand) without a key, with a forged key, and with the admin token instead of an API key; revoked keys; keys compared in constant time | 401 on all; the provider is never contacted | `test_every_v1_route_requires_an_api_key`, `test_missing_or_bad_key_is_rejected_before_upstream`, `test_revoked_key_is_rejected` |
| Authorization bypass | Every `/admin` route without credentials, with a forged session, Basic auth, and a near-miss admin token; every mutating admin route as a viewer; operator vs admin role matrix; cross-project reads of requests, runs, run plans and approvals with another project's key | 401 / 403 / 404 as appropriate; nothing from the other project appears in the response | `test_every_admin_route_requires_credentials`, `test_every_mutating_admin_route_refuses_a_viewer`, `test_role_matrix`, `test_an_api_key_cannot_read_another_projects_runs_plans_requests_or_approvals` |
| API-key handling | Keys are 256-bit random, stored as SHA-256 only, shown once; never in error bodies or logs | No plaintext key, session token or password in the database or in log records | `test_stored_credentials_are_hashes_only`, `test_secrets_are_stored_hashed`, `test_error_bodies_never_contain_the_api_key`, `test_no_credentials_or_prompt_content_reach_the_logs` |
| Session security | Bearer session tokens (no cookies, so no CSRF surface); expiry, logout, disable and password reset end sessions; login lockout; uniform login error (no username enumeration) | As designed | `test_sessions_end_on_logout_expiry_disable_and_password_reset`, `test_login_failures_lock_the_account_and_are_audited`, `test_admin_body_limit_and_login_rate_limit` |
| Operator roles | viewer / operator / admin; the bootstrap token is recorded as bootstrap, not as a person; audit names the authenticated operator | As designed | `test_role_matrix`, `test_bootstrap_token_is_recorded_as_bootstrap_not_as_a_person`, `test_approved_extension_audit_record_names_the_authenticated_operator` |
| Admin endpoints | Enumerated (more than 20 routes); docs/OpenAPI off in production; admin body limit; opaque 500s | As designed | see above, `test_production_defaults_docs_off_and_security_headers`, `test_unhandled_errors_are_opaque` |
| Budget manipulation | Client headers that look like budget or project selectors (`X-DoW-Budget`, `X-DoW-Project`, `X-DoW-Limit`) are ignored; negative budgets refused; approvals extend exactly one budget once; an approval cannot be decided twice | As designed | `test_client_supplied_budget_or_project_headers_change_nothing`, `test_an_approval_cannot_be_decided_twice`, `test_approval_requires_actor_respects_hard_max_and_extends_only_one_budget` |
| Run-ID rotation | New run and agent ids count against a per-key daily cap, also under concurrency | As designed | `test_run_id_rotation_is_capped_per_key_per_day`, `test_concurrent_new_scope_claims_never_exceed_the_cap` |
| Child-run escape | Dropping the parent header, re-parenting, cycles, self-parenting, naming another project's run as parent, grandchildren | Lineage is stored at creation and used for roll-up; re-parenting and cycles are refused; another project's run is never touched | `test_child_runs_cannot_escape_their_parent_or_reach_another_project` |
| Unpriced parameters | Tools, audio, files, predicted outputs, service tiers, thinking budgets outside policy, `n` > 1 abuse | Refused before the provider | `test_unpriced_parameters_and_tools_are_refused_before_the_provider`, `test_audio_and_file_inputs_are_refused` |
| Request-size abuse | Oversized bodies (checked from Content-Length and while reading), long or malformed scope ids, run-registration body size | 413 / 400 before parsing or storage | `test_oversized_body_is_refused_before_parsing`, `test_scope_ids_are_validated_before_storage`, `test_run_registration_body_is_size_limited` |
| Replay | Identical client requests are separate provider calls and are each charged once; duplicate settlement is a no-op; approval and held-run decisions are once-only; logged-out sessions cannot be reused | As designed | `test_duplicate_client_requests_are_each_charged_once`, `test_duplicate_settlement_is_a_no_op`, `test_an_approval_cannot_be_decided_twice` |
| Concurrency, reservation and settlement races | Property-based ledger invariants; concurrent reservations across keys, agents, runs and window boundaries; settle vs expire | No overspend; each settlement applies exactly once | `test_ledger_invariants_hold_for_any_operation_sequence`, `test_concurrent_settle_and_expire_apply_exactly_once`, `test_concurrent_reservations_never_overspend` |
| Streaming interruption | Truncated streams, client disconnects, provider errors mid-stream, runaway output, kill switch mid-stream | Charged conservatively; reservation kept until settled | `test_truncated_stream_is_incomplete_and_keeps_reservation`, `test_client_disconnect_without_usage_is_charged_in_full`, `test_streaming_cuts_off_runaway_upstream` |
| Provider and database failures | DB down at authentication, authorization, settlement; provider timeouts and unreachable provider | Fail closed (503 / block); timeouts after send charged as worst case | `test_db_down_at_authentication_is_503_not_500`, `test_db_down_at_authorization_blocks`, `test_provider_timeout_after_send_is_charged_as_worst_case` |
| Sensitive data exposure | Prompts and responses are not stored in the ledger; logs carry no credentials or prompt text (checked on raw records, before redaction); health endpoints expose no secrets | As designed | `test_no_credentials_or_prompt_content_reach_the_logs`, `test_logs_redact_credentials` |
| Logging and audit integrity | Admin changes audited with the actor; evidence packages are deterministic and tamper-evident; the live harness refuses to write output containing a credential | As designed, with the limit below | `test_admin_changes_are_audited_with_the_actor`, `test_package_is_deterministic_verifiable_and_tamper_evident` |

## Tooling results (2026-12-01)

- `pip-audit -r backend/requirements.txt`: no known vulnerabilities after the pins above.
- `ruff check` (pyflakes, pycodestyle errors, bugbear; config in `backend/ruff.toml`): clean.
- `mypy` (gateway and SDK; config in `backend/mypy.ini`): clean with `strict_optional = False`.

## Additions on 2026-12-08

| Area | Change | Tests |
| --- | --- | --- |
| Audit integrity | Hash-chained audit log with optional HMAC key; verification names the first changed, deleted or truncated event; concurrent writers form one chain | `test_release_audit_chain.py` |
| Second factor | TOTP (RFC 6238) enrolment and login; replayed and wrong codes refused and counted toward lockout; required in production; admin reset | `test_release_mfa.py` |
| Bootstrap token | Disabled in production once an enabled admin exists | `test_bootstrap_token_stops_once_an_admin_exists_when_configured` |
| Per-project scope | Scoped operators get 404 outside their projects (including keys, approvals and requests owned elsewhere) and on cross-project routes | `test_release_project_scope.py` |
| Live provider | Full live validation against Gemini (`gemini-3.5-flash-lite`) | [gemini.md](gemini.md) |

## Remaining risk (not fixed in this release)

- **Audit log integrity depends on the HMAC key staying secret.** Since 2026-12-08 audit events are hash-chained
  (`audit-verify`, `GET /admin/audit/verify`); without `DOW_AUDIT_HMAC_KEY`, someone with database write access could
  recompute the chain after an edit. Events written before migration 0012 are unchained.
- **Type checking without strict Optional.** Turning on `strict_optional` reports about 50 places where Optional rows
  are checked at run time rather than by the type checker. Tests cover those paths; the type check does not.
- **The bootstrap admin token is a shared secret.** In production it stops working once an enabled admin operator
  exists (unless `DOW_ADMIN_TOKEN_AFTER_SETUP=1`); elsewhere, rotate or unset it once operator accounts exist.
- **No external review.** Nothing here has been reviewed by a third party.
