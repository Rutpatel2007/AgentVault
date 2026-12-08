# Denial of Wallet 1.0.0-rc1 release notes

Released 2026-12-01. First release candidate. Full list of changes: [CHANGELOG.md](../CHANGELOG.md).

Denial of Wallet is an OpenAI-compatible gateway that enforces LLM spending limits **before** a request reaches the
provider: per project, key, agent and run (including parent and child runs), with request caps, reasoning reserves,
human approvals, a Digital Twin that plans a run's budget in advance, and a micro-dollar ledger that settles every
request against what the provider reports.

> **Validation status.** Every result below comes from the built-in mock provider. Nothing in this release has been
> run against a live provider. The Gemini validation harness is ready and needs a key (see "Gemini" below).

## Highlights

- **Ready to deploy:** a Docker image (non-root, no secrets baked in), a compose stack with Postgres 16, startup
  configuration checks, health endpoints, and backup, restore and rollback procedures. These were tested on the
  stack itself.
- **Executable acceptance test:** `python -m tools.acceptance` brings up a clean deployment and runs 30 release steps,
  including a restart and a persistence check. The result is **30/30** on 2026-12-01
  ([report](reports/acceptance-2026-12-01.md)).
- **Security Lab** at `/lab` has eight sections: Live Gateway Monitor, Attack Laboratory, Failure Demonstration,
  Human Approval, Digital Twin, Economic Ledger, Evidence and Audit, and Runaway Research Agent. Every number
  carries a provenance label.
- **Python SDK 1.0.0rc1** has typed errors, streaming, usage inspection, approval and plan waiting, and nine
  examples.
- **CI** on every push and pull request runs lint, type checks, a dependency audit, tests on SQLite and Postgres, the
  SDK, the Lab script check, a Docker build and the acceptance test. No CI job can call a paid provider.

## Behaviour changes to know about

- The **Digital Twin fails closed** when a project has a `twin_policy`. If no plan qualifies, the run is held until
  an operator approves a plan or rejects the run. Without a policy, the Twin's thresholds are advisory and the
  cheapest plan that passes the gateway's checks runs.
- The **legacy hackathon API** is off by default. The gateway route is the only one that can reach a provider.
- **Admin routes** always answer 401 when credentials are missing or invalid.
- **`stream`** must be `true` or `false`.

## Release benchmark (mock provider)

`python -m benchmark.run_final`: 124 workloads (72 legitimate, 52 attacks) and 43,108 requests per configuration.
Full report with every calculation and denominator:
[FINAL.md](../backend/benchmark/results/final_1.0.0-rc1/FINAL.md).

| Metric (release default config `dow_phase4`) | Result | Single dollar cap |
|---|---|---|
| Attack bill prevented | 85.1% of $1,219.74 | 1.1% |
| Attack workloads with an intervention (recall) | 48 / 52 (0.923) | 4 / 52 |
| Legitimate workloads with an intervention (false-positive rate) | 0 / 72 | 0 / 72 |
| Legitimate task success / workloads completed | 99.55% / 66 of 72 | same |
| Spend above reservations | $0.88 | $8.81 |
| Conservative overcharge (missing or truncated usage) | $8.21 | $0.17 |
| Undercharge | $0.00 | $0.00 |
| Reconciliation failures | 0 / 124 workloads | 0 |
| Gateway overhead p50 / p95 / p99 (in-process, SQLite) | 14 / 29 / 40 ms | 10 / 21 / 31 ms |
| Failure scenarios recovered | 14 / 14 | |

Reading these numbers:

- **The four attacks with no intervention** are all `overthink` workloads. These are reasoning-heavy requests that
  stay inside every budget. Their bill was still cut by about a third through reasoning reserves and caps, but nothing
  was blocked.
- **All six legitimate workloads that did not complete** are in the unreliable-provider family. The incomplete
  requests are provider errors, and they are the same in every configuration.
- **The conservative overcharge is deliberate.** When usage is missing or a stream is truncated, the gateway charges
  the reservation rather than guess. Operators can correct those charges afterwards.
- **The Digital Twin's prediction error is high:** MAPE 44% over 19 runs, and every run was underestimated. Those
  runs are synthetic, with fewer than 20 of them, so the number says nothing about real accuracy.

## Gemini

The gateway talks to Gemini through its OpenAI-compatible endpoint. To validate it live, add `GEMINI_API_KEY` in your
environment's settings, then run `cd backend && python -m tools.live_validation --dry-run` to see the plan. After that,
run it again with `--yes --accept-residual-exposure`. The harness defaults to a $0.05 maximum and runs only safe
scenarios unless you pass `--reasoning` or `--stress`. It writes a report, a results file and an evidence package with
credentials redacted. Details are in [live-validation.md](live-validation.md) and [gemini.md](gemini.md).

## Known limitations

See [known-limitations.md](known-limitations.md). The main ones: there is no live validation yet; the benchmarks
are synthetic; Twin accuracy is unknown; there is no SSO or MFA; and the audit table can be changed by anyone with
database write access (exported evidence is tamper-evident).
