# Stage A audit: verified capability matrix (2026-12-01)

> **Status after the release work (1.0.0-rc1, 2026-12-01).** This matrix records the Stage A baseline and is kept
> as it was. Every **P**, **I** and **M** row for deployment, DX, Lab, live validation, CI, the final benchmark and the
> acceptance test was addressed in stages B to H. The release state is in
> [reports/final-engineering-report.md](reports/final-engineering-report.md). That report sorts every capability into
> five groups: implemented and tested; live-validated (none); ready for live validation; known limitations; out of
> scope. Still open: no capability is **L**, and the native Gemini API remains out of scope.

Baseline inspected: the Phase 4 tree (gateway `backend/app/gateway`, 10 Alembic migrations, SDK `sdk/python`,
Security Lab `/lab`, benchmarks `backend/benchmark`, reports in `docs/` and `backend/benchmark/results/*`).
Baseline test run: **358 backend tests pass on SQLite and PostgreSQL 16, 45 engine tests pass** (2m40s).

Reports were treated as claims. A capability is "tested" only if a test asserts the *effect* (for example
what the provider actually received), not only that a decision was recorded.

Legend: **T** implemented and tested · **L** implemented and live-validated · **I** implemented, insufficiently
validated · **P** partially implemented · **M** missing.

No capability is **L**: no live-provider request has ever been made (no key was configured). Every number in
the historical reports is MOCK_PROVIDER.

## Gateway

| Capability | Status | Evidence / gap |
| --- | --- | --- |
| Key auth (`dow_sk_`, SHA-256 at rest), 401 on bad key, 503 fail-closed on DB error | T | `test_gateway.py` |
| Parameter allow-list; unpriced tools/content/params refused before forwarding | T | `test_phase3_enforcement.py` |
| Project/key/agent/run scopes, scope-id validation, `require_run_id`, new-scope cap | T | phase3 tests |
| Worst-case reservation (atomic conditional UPDATE, ordered rows) | T | concurrency tests (20 threads) |
| Streaming relay, injected `include_usage`, mid-stream kill switch, overrun cut | T | `test_gateway.py` |
| Settlement idempotency, late settlement of expired reservation | T | `test_phase4_accounting.py` |
| Uncertain usage → full reservation, operator correction | T | phase4 accounting |
| Single enforcement path | **P** | `/v1/chat/completions` is the only forwarding route, BUT the legacy hackathon API (`/agents/*`, `/events`, `/digital-twin/*`, `/dashboard/*`) is mounted unauthenticated on the same app and `/agents/{id}/ai-analysis` calls Gemini directly with the server key, outside the gateway. |
| Production defaults (CORS, security headers, readiness, structured logs, docs off) | **M** | only `/health`; FastAPI `/docs` always on; legacy routes return `str(exc)` |
| Startup config validation | **M** | invalid ints crash with a stack trace; no production checks |

## Accounting

| Capability | Status | Evidence / gap |
| --- | --- | --- |
| Micro-USD integer ledger, provider vs estimated vs reserved usage source | T | |
| Pricing version hash recorded per request | T | |
| Reconciliation report, expired reservations charged in full | T | |
| Audit trail of accounting changes | T | `dow_audit_events` |
| SQLite and PostgreSQL | T | suite runs on both |
| Property-based ledger invariants | **M** | only example-based tests |
| Window straddling (request reserved in one day, settled in next) | I | documented: charged to settle window |

## Interventions (effect, not just record)

| Action | Status | Effect verified by |
| --- | --- | --- |
| ALLOW / WARN | T | header + 200 |
| THROTTLE | T | 429 + Retry-After, no provider call |
| CLAMP | T | ledger `max_output_tokens`; tests also read the provider-side request body |
| DOWNGRADE | T | provider served model = downgrade target |
| HOLD | T | 402 + pending approval, no provider call; SDK retry after approval |
| BLOCK | T | provider call counter unchanged |

## Approvals, parent-child, Twin

| Capability | Status | Evidence / gap |
| --- | --- | --- |
| Approval: scope, suggested/max extension, expiry, approve/reject, replay (`not_pending`), audit | T | phase3/phase4 tests |
| Extension separate from permanent limit | T | `extension_micros` column |
| Parent lineage fixed at creation, ancestors charged, child/depth limits | T | `test_phase4_runs.py` |
| Multi-agent example through the real gateway | P | SDK test uses mock in-process; no stand-alone example |
| Twin plans + assumptions + range + stored before execution | T | `test_phase4_twin.py` |
| **Twin fail-closed when no admissible plan** | **M** | `twin_link.predict` falls back to the cheapest rejected plan (`fallback_no_admissible_plan`) and the run executes |
| Gateway-policy verdict on plans | P | computed and stored, but does not affect execution |
| Prediction error by workload type | M | one global error figure only |
| Use of observed history to keep budgets conservative | M | |

## Deployment, DX, Lab, live validation, CI

| Capability | Status | Evidence / gap |
| --- | --- | --- |
| Dockerfile + compose (Postgres, health check) | P | compose defaults to the paid upstream; no restart policy, logging, prod/dev env files; migrations run by every replica at startup (OK for one replica) |
| Docker image builds | I | CI builds it; never run end-to-end in this audit before Stage C |
| `.env.example` | P | ~8 of the needed variables |
| Backup/restore, migration rollback docs | M | |
| SDK: scopes, typed error, approval wait, run summary | T | |
| SDK: streaming helper, error subclasses, usage inspection, no swallowed errors | **P** | `run()` swallows `complete_run` errors; one error class |
| Examples | P | 4 of the 9 requested (no streaming, budget exhaustion, runaway, approval, twin, parent-child stand-alone) |
| Developer docs | P | one 35 KB gateway document (since split into `docs/`); README was the hackathon pitch |
| Security Lab: monitor, attacks, ledger, twin, evidence+approvals | T | `test_phase4_lab.py`, browser-checked in Phase 4.7 |
| Lab: separate Failure, Approval, Runaway views | P | reachable only as scenario cards |
| Live validation harness (`tools.live_validation`) | P | no confirmation prompt, no test plan display, no model check, no provider-error/timeout scenario, no evidence package, no worst-case ceiling pre-check (unbounded reasoning can exceed the ceiling) |
| Native Gemini API | M (out of scope) | gateway speaks the OpenAI-compatible endpoint only; documented |
| CI | P | engine + backend tests + docker build; no lint, type check, SDK, lab page check, migration up/down |
| Git, changelog, release version | M | no repository history; version 0.4.0 |
| Final benchmark incl. overhead, prediction error, failure recovery | P | Phase 4 benchmark lacks those three |
| Executable acceptance test | M | |

## Inconsistencies between reports and code

1. `router.py` docstring says `X-DoW-Parent-Run` is "recorded now, enforced per branch later"; it has been enforced since Phase 4.5.
2. `README.md` describes an anomaly-detection "Attack Detection Engine"; the gateway enforces deterministic budgets and policies only. The anomaly code is the legacy dashboard's, which is not on the enforcement path.
3. Phase 4.8 notes call the Twin linked to enforcement; it is, but only for the budget, not for plan admissibility (fail-open gap above).
4. `.env.example` says leaving `DOW_ADMIN_TOKEN` empty "disables the admin API"; operators can still log in with `/admin/login` since Phase 4.4.
5. `docker-compose.yml` says the mock profile needs "no keys"; the gateway service still defaults to the Gemini URL, and a request then fails with 503 `upstream_not_configured` unless `.env` repoints it.
6. `backend/test_gemini.py` is a stray script that calls Gemini directly; not part of the product.
