# Benchmarks

All benchmark results so far are mock-provider evidence (`MOCK_PROVIDER`), not live measurements. Frozen
results under `backend/benchmark/results/` are never modified.

`cd backend && python -m benchmark.run` replays the 66 Phase 2 workloads (normal traffic and attacks modelled on
documented incidents) through this gateway. The Phase 2 results are frozen in
`backend/benchmark/results/phase2_baseline/`. `python -m benchmark.run_phase3` adds the Phase 3 families
(retry storm, model escalation, multi-agent amplification, missing ids, id rotation, streaming overrun; coding
agents, heavy legitimate reasoning, concurrent users), compares unprotected / single cap / Phase 2 / Phase 3 /
Phase 3 with a simulated approval operator, runs nine injected failure scenarios, and writes
`backend/benchmark/results/phase3/RESULTS.md`. All of it is mock-provider evidence. `python -m benchmark.run_phase4` adds parent/child research agents, an unreliable provider and hierarchical fan-out, compares single cap, the Phase 2 and Phase 3 configurations and Phase 4, and reports both the ledger charge and the mock provider's bill: `backend/benchmark/results/phase4/RESULTS.md`. It checkpoints each result, so it can resume or run as parallel processes (`--configs ... --no-summary`, then `--summarize-only`).

## Release benchmark (1.0.0-rc1)

```bash
cd backend && python -m benchmark.run_final          # about an hour on 5 cores; --quick for a smoke run
```

Runs the Phase 4 harness on the release code into `backend/benchmark/results/final_1.0.0-rc1/` (a new folder; the
frozen `phase2_baseline`, `phase2_rerun_phase3_code`, `phase3` and `phase4` folders are refused as outputs), one
process per configuration, then writes `FINAL.md`. `FINAL.md` lists each release metric separately with its
calculation and denominator: attack bill prevented, recall, precision, false-positive rate, legitimate task success
and completion, spend above reservations, conservative overcharge, undercharge, reconciliation failures, gateway
overhead, time to first intervention, twin prediction error and failure recovery, plus a breakdown for legitimate,
unplanned, multi-agent, concurrent and attack workloads and a comparison with the frozen Phase 4 result. Its live
section says "not run": the benchmark never calls a paid provider. `--report-only` rebuilds `FINAL.md` from
`results.json`.

The headline configuration is `dow_phase4` (the release default). `dow_phase4_hold` uses a simulated operator with
perfect knowledge and is an upper bound, not a measurement. Policy values come from legitimate workloads only;
nothing is tuned on the attacks.
