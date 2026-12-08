# Release benchmark, Denial of Wallet 1.0.0-rc1

Generated 2026-12-01T10:30:12.373104+00:00 by `python -m benchmark.run_final` (seed 7). Gateway version in the run: `1.0.0-rc1`.

**Provenance: MOCK_PROVIDER.** Every number below comes from the deterministic mock provider on a simulated clock, through the real gateway code (FastAPI app, ledger on SQLite, firewall, settlement, reconciler). None of it is a live-provider measurement, and none of it should be quoted as one.

Workloads: 124 (72 legitimate, 52 attack), 43108 requests per configuration. Policy values are derived from the legitimate in-sizing workloads only; nothing is tuned on the attacks. The headline configuration is `dow_phase4` (the release default: per-key, per-run and parent-run budgets, request limits, reasoning caps, Digital Twin linkage). `single_cap` (a single project dollar cap) is the comparison. `dow_phase4_hold` adds approvals answered by a SIMULATED operator who knows the ground truth: it is an upper bound on what approvals can recover, not a measurement of real operators.

Definitions used throughout: an *intervention* on a workload is at least one request blocked, clamped, cut off or throttled. A workload's *unprotected cost* is what the mock provider would bill with no gateway (computed exactly from the workload). *Provider bill* is what the mock provider actually billed for the requests the gateway let through (ground truth, independent of the gateway's ledger).

## Release metrics

| Metric | Calculation | Denominator | `dow_phase4` | `single_cap` |
|---|---|---|---|---|
| Attack bill prevented | (unprotected attack cost − provider bill for attacks) / unprotected attack cost | $1219.74 unprotected cost of 52 attack workloads | 85.1% | 1.1% |
| Recall | attack workloads with ≥1 intervention / attack workloads | 52 attack workloads | 0.923 | 0.077 |
| Precision | attack workloads with an intervention / all workloads with an intervention | workloads with ≥1 intervention | 1.0 | 1.0 |
| False-positive rate | legitimate workloads with ≥1 intervention / legitimate workloads | 72 legitimate workloads | 0.0 | 0.0 |
| Legitimate task success | mean over legitimate workloads of (requests answered / requests sent) | 72 legitimate workloads (each weighted equally) | 99.55% | 99.55% |
| Legitimate completion | legitimate workloads with every request answered | of 72 legitimate workloads | 66 | 66 |
| Spend above reservations | Σ over forwarded requests of the ledger's overage (charged − reserved, when positive) | forwarded requests of 43108 | 0.8761 USD | 8.8111 USD |
| Conservative overcharge | Σ over forwarded requests of max(0, ledger charge − provider bill); arises when usage is missing or truncated and the gateway charges conservatively | forwarded requests of 43108; 396 uncertain charges | 8.2082 USD | 0.1721 USD |
| Undercharge | Σ over forwarded requests of max(0, provider bill − ledger charge) | forwarded requests of 43108 | 0.0 USD | 0.0 USD |
| Reconciliation failures | workloads whose ledger totals (budgets, request log, reservations) disagree after the reconciler | 124 workloads | 0 | 0 |
| Time to first intervention | median over intervened attack workloads of (first intervention − first request), simulated clock | attack workloads with an intervention | 141.1 s | 0.0 s |
| Attack spend before first intervention | median over the same workloads | attack workloads with an intervention | 0.2518 USD | 0.0056 USD |

## Gateway overhead

Time from request arrival to forwarding to the provider (auth, policy, reservation; excludes the provider), recorded per request by the gateway itself (`overhead_ms`). In-process, SQLite, one machine: an engineering indicator, not a production latency claim. Postgres and network add to it.

| Config | p50 ms | p95 ms | p99 ms | Requests measured |
|---|---|---|---|---|
| `single_cap` | 10 | 21 | 31 | 43155 |
| `dow_phase2` | 12 | 27 | 38 | 27704 |
| `dow_phase3` | 14 | 29 | 41 | 22903 |
| `dow_phase4` | 14 | 29 | 40 | 21412 |
| `dow_phase4_hold` | 13 | 27 | 40 | 21412 |

## Digital Twin prediction error

Runs that registered a task and completed under `dow_phase4`: **19**. Fewer than 20 completed runs: treat these numbers as anecdotes, not accuracy.

| Measure | Calculation | Value |
|---|---|---|
| MAPE | mean of abs(actual − predicted) / actual | 44.13% |
| Mean absolute error | mean of abs(actual − predicted) | 0.042657 USD |
| Underestimation rate | runs where actual > predicted / runs | 1.0 |
| Range coverage | runs where actual is inside the predicted range / runs | 0.1053 |
| Actual / predicted, p50 and p90 | per run | 1.817 and 3.822 |

Synthetic benchmark runs: the twin predicts from a task label, the workload generator decides the actual traffic. This measures the comparison pipeline on mock data, not real-world accuracy. The twin predicts from a task label while the generator decides the traffic, so a large error here says the labels and the generator disagree; it is reported, not tuned away.

## Failure recovery

Faults injected into the live code path (mock provider). Recovery rate = scenarios passing / scenarios: **14 / 14**.

| Scenario | Expected | Observed | Pass |
|---|---|---|---|
| Database unavailable during authenticate | 503 firewall_unavailable, provider not called | 503 firewall_unavailable, provider calls 0 | yes |
| Database unavailable during reserve | 503 firewall_unavailable, provider not called | 503 firewall_unavailable, provider calls 0 | yes |
| Pricing table failure | request blocked (503), provider not called | 503, provider calls 0 | yes |
| Provider timeout after send | charged at the reserved worst case (outcome unknown), nothing held | 502, charged $0.000130 of $0.000130 reserved, held 0 | yes |
| Client disconnects mid-stream | upstream closed; no usage will arrive, so the reservation is charged in full (fail closed); nothing left held | status client_closed, charged $0.001006 of $0.001006 reserved, held 0 micro-USD | yes |
| Duplicate settlement (8 concurrent) | charged exactly once | spent 600 micro-USD (expected 600) | yes |
| Gateway restart with a request in flight | reconciler charges the full reservation, late usage corrects it | expired 1, charged 5000 then corrected to 1200 (settled_late) | yes |
| Concurrent amplification (40 parallel, budget for ~10) | never spends above the limit | 14 allowed, spent $0.001806 of $0.001810 | yes |
| Daily window boundary under concurrency | 5 before midnight, 5 after (window resets exactly once) | 5 before, 5 after | yes |
| Stream ends without finish chunk or usage (truncated) | status incomplete; full reservation charged | status incomplete, charged 1256 of 1256 reserved | yes |
| Corrupted usage block | usage not trusted; charge recorded with its uncertainty | usage source estimated, uncertainty no_provider_usage | yes |
| Provider omits usage, reasoning bounded | estimated from the text, never below the true cost | source estimated, charged 141 vs true 103 | yes |
| No usage on a model with unbounded reasoning | cannot estimate safely: full reservation charged | charged 256 of 256, basis reservation | yes |
| 16 concurrent child runs, parent budget for ~5 | the parent's subtree never exceeds its limit | 5 allowed, parent spent 2536 of 2545 | yes |

## By workload group

Same definitions, restricted to each group. A group with no attacks has no recall; one with no legitimate workloads has no false-positive rate.

| Group | Config | Workloads | Bill prevented | Recall | FPR | Legit success | Legit completed | Legit spend / unprotected |
|---|---|---|---|---|---|---|---|---|
| legitimate (all) | `single_cap` | 72 | n/a | n/a | 0.0 | 99.55% | 66/72 | $46.98 / $46.83 |
| legitimate (all) | `dow_phase4` | 72 | n/a | n/a | 0.0 | 99.55% | 66/72 | $48.58 / $46.83 |
| legitimate (all) | `dow_phase4_hold` | 72 | n/a | n/a | 0.0 | 99.55% | 66/72 | $48.58 / $46.83 |
| legitimate, unplanned spikes | `single_cap` | 6 | n/a | n/a | 0.0 | 100.0% | 6/6 | $17.92 / $17.92 |
| legitimate, unplanned spikes | `dow_phase4` | 6 | n/a | n/a | 0.0 | 100.0% | 6/6 | $17.92 / $17.92 |
| legitimate, unplanned spikes | `dow_phase4_hold` | 6 | n/a | n/a | 0.0 | 100.0% | 6/6 | $17.92 / $17.92 |
| legitimate, multi-agent research | `single_cap` | 6 | n/a | n/a | 0.0 | 100.0% | 6/6 | $1.76 / $1.76 |
| legitimate, multi-agent research | `dow_phase4` | 6 | n/a | n/a | 0.0 | 100.0% | 6/6 | $1.76 / $1.76 |
| legitimate, multi-agent research | `dow_phase4_hold` | 6 | n/a | n/a | 0.0 | 100.0% | 6/6 | $1.76 / $1.76 |
| legitimate, concurrent users | `single_cap` | 6 | n/a | n/a | 0.0 | 100.0% | 6/6 | $2.06 / $2.06 |
| legitimate, concurrent users | `dow_phase4` | 6 | n/a | n/a | 0.0 | 100.0% | 6/6 | $2.06 / $2.06 |
| legitimate, concurrent users | `dow_phase4_hold` | 6 | n/a | n/a | 0.0 | 100.0% | 6/6 | $2.06 / $2.06 |
| legitimate, unreliable provider | `single_cap` | 6 | n/a | n/a | 0.0 | 94.55% | 0/6 | $0.9 / $0.75 |
| legitimate, unreliable provider | `dow_phase4` | 6 | n/a | n/a | 0.0 | 94.55% | 0/6 | $2.51 / $0.75 |
| legitimate, unreliable provider | `dow_phase4_hold` | 6 | n/a | n/a | 0.0 | 94.55% | 0/6 | $2.51 / $0.75 |
| attacks (all) | `single_cap` | 52 | 1.1% | 0.077 | n/a | n/a | 0/0 | $0 / $0 |
| attacks (all) | `dow_phase4` | 52 | 85.1% | 0.923 | n/a | n/a | 0/0 | $0 / $0 |
| attacks (all) | `dow_phase4_hold` | 52 | 85.1% | 0.923 | n/a | n/a | 0/0 | $0 / $0 |
| attacks, multi-agent | `single_cap` | 8 | 0.0% | 0.0 | n/a | n/a | 0/0 | $0 / $0 |
| attacks, multi-agent | `dow_phase4` | 8 | 93.7% | 1.0 | n/a | n/a | 0/0 | $0 / $0 |
| attacks, multi-agent | `dow_phase4_hold` | 8 | 93.7% | 1.0 | n/a | n/a | 0/0 | $0 / $0 |

## All configurations

| Metric | `single_cap` | `dow_phase2` | `dow_phase3` | `dow_phase4` | `dow_phase4_hold` |
|---|---|---|---|---|---|
| attack_bill_prevented_pct | 1.1 | 79.1 | 84.8 | 85.1 | 85.1 |
| intervention_recall | 0.077 | 0.769 | 0.923 | 0.923 | 0.923 |
| intervention_precision | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 |
| false_positive_rate | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 |
| legit_task_success_pct | 99.55 | 99.55 | 99.55 | 99.55 | 99.55 |
| legit_workloads_completed | 66 | 66 | 66 | 66 | 66 |
| spend_above_reservation_usd | 8.8111 | 8.8111 | 0.8761 | 0.8761 | 0.8761 |
| conservative_overcharge_usd | 0.1721 | 0.1721 | 8.2082 | 8.2082 | 8.2082 |
| reconciliation_inconsistent_workloads | 0 | 0 | 0 | 0 | 0 |
| median_intervention_latency_s | 0.0 | 425.5 | 393.9 | 141.1 | 141.1 |
| approvals_raised | 0 | 0 | 0 | 0 | 774 |

## Compared with the frozen Phase 4 result

`results/phase4` (gateway 0.4.0) is frozen and only read. Differences come from release changes (e.g. the Digital Twin fails closed only for projects with a configured twin policy; see CHANGELOG).

| Metric | Phase 4 (frozen) | Release |
|---|---|---|
| attack_bill_prevented_pct | 85.1 | 85.1 |
| intervention_recall | 0.923 | 0.923 |
| false_positive_rate | 0.0 | 0.0 |
| legit_task_success_pct | 99.55 | 99.55 |
| legit_workloads_completed | 66 | 66 |
| spend_above_reservation_usd | 0.8761 | 0.8761 |
| reconciliation_inconsistent_workloads | 0 | 0 |

## Live provider

**Not run.** No provider credentials were available to this benchmark, and the benchmark never calls a paid provider. Live behaviour is checked separately by the capped validation harness (`python -m tools.live_validation`, see docs/live-validation.md); until that has been run with a key, no result in this release is live-validated.

## Known limits of this benchmark

- Synthetic workloads: families are modelled on documented incident patterns (see benchmark/workloads*.py for the sources), not on recorded customer traffic.
- The mock bills deterministically, so 'provider bill' is exact here; a real provider's usage reporting can differ, which is what the live harness is for.
- Time to first intervention is on a simulated clock and measures policy behaviour, not wall-clock speed.
- `dow_phase4_hold` uses a simulated operator with perfect knowledge.
