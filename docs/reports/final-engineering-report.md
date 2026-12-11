# Final engineering report: Denial of Wallet 1.0.0-rc1

Date: 2026-12-01. Scope: the productization of the Phase 4 Runtime Economic Firewall, done in stages A to H (audit,
reliability, deployment, SDK and docs, Security Lab, Gemini harness, QA, release).

Each capability below sits in one of five categories:

1. Implemented and tested
2. Implemented and live-validated
3. Ready for live validation once credentials are supplied
4. Known limitations
5. Explicitly out of scope

"Tested" means an automated test asserts the *effect*, for example what the provider received or what was charged.
It does not mean only that a decision was recorded. All testing used the built-in mock provider.

## Verification run for this report

| Check | Command | Result |
|---|---|---|
| Backend suite, SQLite and PostgreSQL 16 | `cd backend && DOW_TEST_POSTGRES_URL=... python -m pytest -q` | 478 passed |
| Engine suite | `cd twin_engine && python -m pytest -q tests` | 45 passed |
| Acceptance test on a clean Docker deployment | `cd backend && python -m tools.acceptance` | 30/30 ([report](acceptance-2026-12-01.md)) |
| Release benchmark (mock) | `cd backend && python -m benchmark.run_final` | [FINAL.md](../../backend/benchmark/results/final_1.0.0-rc1/FINAL.md) |
| Lint | `cd backend && ruff check app tools benchmark tests ../sdk/python` | clean |
| Types | `cd backend && mypy` | clean (strict Optional off) |
| Dependency audit | `pip-audit -r backend/requirements.txt` | no known vulnerabilities |
| Generated API reference | `cd backend && python -m tools.gen_api_docs --check` | up to date |

## 1. Implemented and tested

**Gateway and enforcement**
- An OpenAI-compatible `/v1/chat/completions` endpoint, with streaming and non-streaming responses.
- Project API keys, stored hashed.
- Budgets at five scopes (project, key, agent, run and parent run), in total, daily and per-minute windows.
- Request caps and a per-key cap on new scopes, which defeats run-ID rotation.
- Reasoning-token reserves and caps.
- Graduated interventions: WARN, THROTTLE, CLAMP, DOWNGRADE (opt-in), HOLD and BLOCK.
- Parameters, tools and content the gateway cannot price are refused before the provider.

**Ledger**
- Atomic micro-dollar reservations, and settlement from provider usage.
- When usage is missing or the response is truncated, the gateway charges conservatively or estimates.
- The reconciler charges expired reservations, and late usage corrects them.
- Operators can correct charges, and every correction is audited.
- Ledger invariants are checked by property-based tests and concurrency tests.

**Runs**
- Parent and child lineage is fixed at creation and rolled up to every ancestor. Re-parenting, cycles and
  cross-project parents are refused.
- Per-parent child caps.

**Approvals (HOLD)**
- A single, deduplicated approval per exhausted budget.
- A hard maximum on any extension, and an extension applies to exactly one budget.
- Extensions expire.
- An approval can be decided only once.

**Digital Twin**
- Three plans per run, each checked against the project's `twin_policy` and the gateway's own checks.
- Fails closed when a policy is configured: held runs, operator approve or reject, and no silent substitution of a
  plan the client asked for.
- Advisory when no policy is configured.
- The selected plan sets the run's limits, and predicted cost is compared with actual cost.

**Operators**
- Viewer, operator and admin roles.
- Sessions with expiry, logout and revocation.
- Account lockout after failed logins, and a once-only bootstrap.
- Every admin change is audited with the authenticated actor.

**Evidence**
- Per-request traces and provenance labels.
- Deterministic, tamper-evident evidence packages, with export and verify from both the API and the CLI.

**Deployment**
- Configuration validation at startup and production defaults.
- Security headers, CORS restricted to configured origins, body limits, a login rate limit, and log redaction.
- Health and readiness endpoints that fail closed.
- Alembic migrations 0001 to 0011, with one revision of rollback tested.
- A Docker image and compose stack. Backup and restore with pg_dump were exercised on the stack.

**SDK and examples**
- `dow_sdk` 1.0.0rc1 with 11 typed errors, streaming, usage inspection, rate-limit retry, approval waiting and plan
  waiting.
- Nine examples run end to end against mock projects.

**Security Lab**
- Eight sections with loading, empty and error states, held-run decisions and a layout that works at phone width.
- Every API call the page makes is checked against a real route.
- Browser-checked.

**Gemini harness in mock and dry-run modes**
- Plan, ceiling arithmetic, refusal paths, redaction, the evidence package and the pending report.

**Acceptance and benchmark tooling**
- The 30-step acceptance test, and the release benchmark with per-metric definitions.

**Security regression tests**
- Every admin and `/v1` route, enumerated from the app, requires credentials. Every mutating admin route refuses a
  viewer.
- One project's key cannot read another project's data.
- No credentials or prompt text reach the logs.
- The test suite cannot reach the network.

Details: [security-review.md](../security-review.md).

Release benchmark headline (mock, `dow_phase4`, 124 workloads):

| Metric | Result |
|---|---|
| Attack bill prevented | 85.1% |
| Recall | 0.923 |
| Precision | 1.0 |
| False-positive rate | 0.0 |
| Legitimate task success | 99.55% |
| Legitimate workloads completed | 66 of 72 |
| Spend above reservations | $0.88 |
| Conservative overcharge | $8.21 |
| Reconciliation failures | 0 |
| Gateway overhead (in-process) | p50 14 ms, p99 40 ms |
| Failure recovery | 14/14 |

All of these match the frozen Phase 4 result, so the release hardening cost no protection.

## 2. Implemented and live-validated

**None.** No request has been sent to a live provider during this work. No credentials were configured, and the
release brief forbids reporting Gemini as live-tested without a real run.

## 3. Ready for live validation once credentials are supplied

These are built and tested against the mock. Their real-provider behaviour is what the Gemini harness measures:

- Settlement from Gemini's real usage blocks, including hidden reasoning tokens, `reasoning_effort` and `max_tokens`
  interactions.
- Streaming relay and usage at the end of the stream, against the real provider. This includes client disconnects
  and timeouts.
- Relay of provider errors, for example an out-of-range temperature, with no charge.
- Local refusals that never reach the provider.
- Concurrent reservations against a real run budget. This is opt-in with `--stress`.
- The model check against Gemini's free `GET /models` endpoint.

To run it, set `GEMINI_API_KEY`, then `cd backend && python -m tools.live_validation --dry-run`. After reviewing the
plan, run it again with `--yes --accept-residual-exposure`.

The default ceiling is $0.05. The ceiling holds even if the provider reports unexpected usage: the gateway budget is
the ceiling minus the worst-case reasoning exposure of every request in flight, and the harness stops at the first
overage. Until it has been run, every live claim stays pending.

## 4. Known limitations

The full list is in [known-limitations.md](../known-limitations.md). The ones that matter most:

- **No live validation.** Mock behaviour may differ from Gemini's real usage reporting.
- **The `overthink` attack family gets no intervention.** These reasoning-heavy requests stay inside every budget.
  Reserves cut their bill by about a third, but nothing blocks them. That is the 4 of 52 attacks missed.
- **Fail-closed accounting overcharges** when usage is missing or a stream is truncated: $8.21 across the benchmark,
  which operators can correct. The alternative is undercharging, which the gateway never does ($0.00).
- **Digital Twin accuracy is unknown.** The synthetic runs show a MAPE of 44% and underestimate every time, on 19 runs.
- **Synthetic workloads.** Overhead was measured in-process on SQLite.
- **Operator accounts:** no SSO or MFA, and roles are global.
- **Audit integrity:** the audit table can be changed by anyone with database write access. Exported evidence is
  tamper-evident.
- **Type checking** runs without strict Optional checks.
- **Deployment testing** covered a single replica only, with no load test.

## 5. Explicitly out of scope

- Native provider adapters (native Gemini, Anthropic), embeddings and image generation.
- Billing integration and multiple currencies.
- ML-based anomaly detection on the enforcement path. Enforcement is deterministic policy.
- A hosted or managed service.
- A formal security audit or certification. The release review is internal.

## Release deliverables

| Deliverable | Location |
|---|---|
| Source | repository root (local git, 7 commits from the Phase 4 baseline) |
| Secure configuration templates | `.env.example`, `deploy/env.production.example`, `deploy/env.development.example` |
| Docker | `Dockerfile`, `docker-compose.yml` |
| Migrations | `backend/migrations/versions/0001`–`0011` |
| SDK and examples | `sdk/python` |
| Developer, API and security docs | `docs/` (API reference generated) |
| Benchmark commands and results | `docs/benchmarks.md`, `backend/benchmark/results/final_1.0.0-rc1/` (historical results frozen) |
| Security Lab | `/lab` |
| Evidence export and verification | `GET /admin/projects/{id}/evidence`, `python -m app.gateway.cli evidence-export` / `evidence-verify` |
| CI | `.github/workflows/ci.yml` |
| Release notes, changelog | `docs/release-notes-1.0.0-rc1.md`, `CHANGELOG.md` |
| Known limitations | `docs/known-limitations.md` |
| Gemini instructions | `docs/gemini.md`, `docs/live-validation.md` |
| Acceptance report | `docs/reports/acceptance-2026-12-01.md` |
