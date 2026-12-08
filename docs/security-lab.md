# Security Lab

Open `http://localhost:8000/lab` and sign in as an operator (or paste the bootstrap token). The page is static; every
number on it comes from the authenticated `/admin` API, and each value is labelled with its provenance.

| Section | Reads | What it shows |
|---|---|---|
| Gateway Monitor | `GET /admin/monitor`, `GET /admin/requests/{id}` | Latest requests (2 s refresh) with provenance, decision, reason, whether the provider was contacted, reservation, charge and settlement; click one for the policy and observed values behind the decision, what was forwarded, provider response id and usage, pricing version, uncertainty and the lifecycle trace |
| Attack Lab | `GET /admin/lab/scenarios`, `POST /admin/lab/scenarios/{name}/run`, `GET /admin/lab/runs/{id}` | 12 attacks and the 7 graduated actions; per run: policy, requests by decision, provider contacted vs refused before the provider, ledger charge, spend prevented against an unprotected twin, effect checks, request log and evidence |
| Failure Demonstration | the `failure_recovery` scenario | Each injected fault (auth, pricing, provider error, timeout mid-stream, corrupted usage, truncated stream, client disconnect, duplicate settlement, crash before settlement) with expected vs observed result, settlement, uncertainty and charge |
| Human Approval | `GET /admin/approvals?status=pending`, approve/reject, `GET /admin/held-runs`, `POST /admin/projects/{id}/runs/{run}/resolve` | Held requests (requesting run and agent, exhausted budget, spend, projected spend, requested extension, expiry) and held runs (why held, every plan with its twin-policy and gateway verdicts); decisions under the signed-in identity; the approval and SDK retry demonstration |
| Digital Twin | `/prediction-accuracy`, `/twin/{run_id}` | Stored plans (SIMULATED), live progress against the plan and, after completion, the error against ledger actuals (DERIVED); held and operator-resolved runs; the predicted-vs-actual demonstration |
| Economic Ledger | `/usage`, `/reconciliation`, `/runs/{run_id}` | Budgets ordered project → key → agent → run, run trees with the request-log cross-check, requests with provenance |
| Evidence & Audit | `/audit`, `/evidence` | The audit log and evidence package export (SHA-256 manifest) |
| Runaway Research Agent | the `runaway_research_agent` scenario | The 15-step end-to-end story; pauses for an operator approval; optional live run (see below) |

Every area has a loading state, an empty state that says how to produce data, and an error state with a retry button.
The page works at desktop sizes and down to phone width (390 px) without horizontal page scrolling; wide tables scroll
inside their card.

**How a scenario runs.** Each run creates fresh lab projects with `provider_mode="mock"` (fixed at creation; the
API cannot change it). Requests go through the real ASGI app, the real firewall and the real ledger; a mock project's
upstream is the in-process mock with fault injection, so a lab run cannot reach the configured provider, whatever the
gateway's `DOW_UPSTREAM_BASE_URL` is. Attacks with an unprotected twin send the same traffic to a second lab project
with no limits; spend prevented is the difference between the two ledgers. Scenario results are mock traffic and are
labelled `MOCK_PROVIDER`; they are not live measurements. Lab time travel (expiring a crashed reservation) is scoped
to the lab project. Database outages are not injected (that would take the shared database down); they are covered by
the `test_db_down_*` tests.

**Live version.** Only the Runaway Research Agent has one. It needs the admin role, `DOW_LAB_ALLOW_LIVE=1`, a live
upstream with a key, `confirm_paid=true` and `max_usd` <= 0.05; the approval is audited as `lab.paid_run_approved`.
It has not been run (no credentials configured).

**Roles.** viewers can read everything; operators can run scenarios and decide approvals; admins can start a live run.
