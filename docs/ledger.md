# Ledger and settlement

## Accounting

Each request stores the price version (a hash of the whole price table), the model, the tier and the rates
used, so any charge can be recomputed after a price change. `GET /admin/projects/{id}/reconciliation` checks
that the lifetime project budget equals the sum of all settled, released and expired reservations, and lists
held and overdue reservations, overage and estimated-usage requests.

## Settlement without provider usage

Delivered tokens are never treated as the full bill: a thinking model can be billed for hidden reasoning that
never appears in the stream. Settlement uses, in order:

1. **Provider usage** (`usage_source=provider`): charged exactly; `uncertainty` is null.
2. **A documented estimate** (`estimated`): only when the response ended normally (`[DONE]` or a complete
   JSON body) without usable usage AND hidden reasoning is bounded (reasoning switched off, a non-thinking
   model, or a `reasoning_reserve_tokens`/`reasoning_effort` reserve). Input = the gateway's own count of the
   request (rounded up); output = delivered output + the reserved reasoning tokens.
3. **The full reservation** (`reserved`), or the delivered estimate if higher: in every other case (client left,
   truncated stream, provider error, gateway cut-off, unreadable body, outcome unknown, or unbounded
   reasoning).

Cases 2 and 3 store `uncertainty` = `{reason, basis, detail, delivered_output_tokens_est, ...}`. An operator
replaces an uncertain charge with the provider's authoritative figure (for example from the billing export)
with `POST /admin/requests/{id}/correct` (`actual_usd`, or `input_tokens` + `output_tokens`, plus `source`); the
difference is applied to every budget the reservation covered, `usage_source` becomes `corrected`, the original
reason is kept with a `resolved` record, and the correction is audited and traced. The difference lands in each
budget's *current* window (a day budget that has rolled over sees it today).

**Provider error statuses (4xx/5xx) release the reservation** on the assumption that the provider does not bill
a failed request. This is an assumption to verify per provider, recorded here rather than hidden.

## Failure behaviour (fail closed unless stated)

| Failure | Behaviour | Tested in |
| --- | --- | --- |
| Database down at authentication or authorization | 503 `firewall_unavailable`; provider not called | `test_db_down_*` |
| Pricing failure / unpriced model | 503 / 400; provider not called | `test_pricing_failure_blocks` |
| Auth failure | 401; provider not called | `test_missing_or_bad_key_*` |
| Provider unreachable (connect error) | 502; reservation released ($0) | `test_unreachable_upstream_*` |
| Provider timeout after the request was sent | 502; charged at the reserved worst case (outcome unknown) | `test_provider_timeout_*` |
| Provider 4xx/5xx | error relayed; reservation released | `test_upstream_error_*` |
| Missing or corrupted usage (negative, non-numeric) on a normally finished response | estimate only if hidden reasoning is bounded, else full reservation; uncertainty recorded | `test_corrupted_usage_*`, `test_missing_*`, `test_done_without_usage_*` |
| Stream truncated (no `[DONE]`, no usage) | status `incomplete`; SSE error `upstream_stream_incomplete` sent to the client; full reservation kept, uncertain | `test_truncated_stream_*` |
| Provider error mid-stream (read timeout, reset) | status `upstream_error`; SSE error `upstream_stream_error` sent to the client; full reservation kept, uncertain | `test_provider_error_mid_stream_*` |
| Settlement fails (DB error after the response) | **response is still returned** (the provider already answered); the reservation stays held and the reconciler charges it in full after `DOW_RESERVATION_TTL_S`; a later real settlement corrects it | `test_settlement_failure_*` |
| Gateway crash mid-request | same as above | `test_expired_reservation_*` |
| Client disconnects mid-stream before usage arrives | upstream connection closed; reservation charged in full (no usage will ever arrive) | `test_client_disconnect_*` |
| Gateway cuts a stream (overrun, kill switch) | charged the larger of the full reservation and the relayed-output estimate (tokens generated but not yet sent are covered by the reservation); uncertain | `test_streaming_cuts_off_*`, `test_gateway_cut_off_*` |
| Reservation expires unsettled, then the real usage arrives | charged in full at expiry (uncertainty `reservation_expired_unsettled`), then corrected to the provider figure (`settled_late`) | `test_late_settlement_after_expiry_*` |
| Duplicate settlement | no-op | `test_duplicate_settlement_is_a_no_op` |
| Internal exception in authorization | 503; provider not called | `test_db_down_at_authorization_blocks` |
| Approval queue error | the refusal stands (402), never an allow | code path in `firewall._refuse_budget` |

## Request lifecycle trace

Every request that reaches authorization gets an append-only trace in `dow_request_events`, numbered and
timestamped: `RECEIVED`, `AUTHENTICATED`, `POLICY_EVALUATED`, then `RESERVATION_CREATED` or `BLOCKED`/`HELD`;
for forwarded requests `PROVIDER_FORWARDED`, `PROVIDER_RESPONSE`, `USAGE_EXTRACTED`, `SETTLEMENT`, plus
`STREAM_CUT`, `STREAM_INCOMPLETE`, `PROVIDER_ERROR`, `CLIENT_DISCONNECTED` and `RECONCILIATION` (expiry or late
correction) when they happen. The first events are written in the same transaction as the request log; the rest
in the settlement transaction, so a crash between the two leaves a trace that ends at `RESERVATION_CREATED` and
is closed by the reconciler's `RECONCILIATION` event. Requests refused before authorization (401, 413, bad
JSON) are not logged.

Each request also stores `provider_response_id`, `provider_model` (what the provider says served it),
`provider_usage` (the provider's numbers only: prompt/completion/total, reasoning and cached tokens, hidden
tokens) and `execution_mode`: `live` for a known provider host (Gemini, OpenAI), `mock` for the in-process mock
or when `DOW_EXECUTION_MODE=mock`, otherwise `unverified`. Trace events never contain prompts, completions or
credentials. `GET /admin/requests/{id}` returns the record with its trace.

## Evidence and provenance

Every result is labelled with where it came from: `LIVE_PROVIDER` (observed from a real provider),
`MOCK_PROVIDER` (observed from the mock: tests, benchmarks, Attack Lab), `DERIVED` (computed by the gateway:
costs, estimates, reservation-based charges), `SIMULATED` (Digital Twin predictions) and `UNVERIFIED` (an upstream
of unknown kind).

Each request stores and exposes (`GET /admin/requests/{id}` → `evidence`): request id, timestamps, gateway version,
git commit (`DOW_GIT_COMMIT`, else `git rev-parse`, else `unknown`) and process instance id, execution mode and
provenance, API key id and fingerprint (first 16 hex chars of SHA-256 of the key), run/parent/agent, decision with
structured reasons, reservation, whether the provider was contacted, requested / forwarded / served model, provider
response id, usage with its source and provenance, pricing version and rates, cost, settlement status and
uncertainty. Prompts, completions and credentials are never stored or exported.

`GET /admin/projects/{id}/evidence[?since=&until=&run_id=]` (viewer role) or
`python -m app.gateway.cli evidence-export --project prj_... --out ev.zip` produces an evidence package: a zip of
canonical JSON/JSONL files (requests with provenance, lifecycle traces, reservations, budgets, approvals, audit,
run predictions labelled SIMULATED, reconciliation report) and `manifest.json` with the SHA-256 and size of each
file. The record files are byte-identical for the same database state and filters (sorted keys, fixed record order,
UTC timestamps, fixed zip timestamps), on SQLite and Postgres alike. Exports are audited with the manifest hash.
`cli evidence-verify ev.zip` recomputes every hash.

**What the hashes do and do not show:** they detect changes made to a package after export. They do not prove
the records are authentic or complete: anyone who can write the database, or the package, can produce matching
hashes. Sign the manifest hash, or store it somewhere append-only, if you need that.

## Invariants

Checked by property tests (`backend/tests/test_release_ledger_properties.py`, Hypothesis) over random sequences of
reserve, settle, release, expire and late settlement on SQLite, plus concurrent settle-versus-expire races and
duplicate client requests:

- I1: each budget row's `reserved` equals the sum of the held reservations that include it.
- I2: each budget row's `spent` equals the charges of its settled and expired reservations.
- I3: a reservation is granted only if committed + amount <= limit (+ active extension) on every row.
- I4: settling twice, or settling after expiry, never charges a reservation twice.
- I5: `request_count` equals the reservations that were not released (a released request never reached the provider).
