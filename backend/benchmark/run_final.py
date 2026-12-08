"""Release benchmark (1.0.0-rc1): the Phase 4 harness run on the release code into a NEW folder, then FINAL.md, which
states every release metric separately with its calculation and denominator.

Mock only. Every number here comes from the deterministic mock provider on a simulated clock (provenance
MOCK_PROVIDER). Nothing is a live-provider measurement; the live section says so. The frozen Phase 2/3/4 results are
read for comparison and never written.

  cd backend && python -m benchmark.run_final [--quick] [--jobs N] [--out DIR] [--report-only]

The five configurations run as parallel processes (each checkpoints per workload, so an interrupted run resumes),
then one process builds results.json / RESULTS.md (the Phase 4 report format) and FINAL.md.
"""
import argparse
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from app.gateway import GATEWAY_VERSION
from benchmark.run_phase4 import CONFIGS, FROZEN, RESULTS

HEADLINE = "dow_phase4"          # the release default configuration
BASELINE = "single_cap"          # one project-level dollar cap: the common alternative
SIMULATED_OPERATOR = "dow_phase4_hold"

# Workload groups the release brief asks for, by family (see benchmark/workloads*.py for each generator).
GROUPS = {
    "legitimate (all)": lambda r: not r["malicious"],
    "legitimate, unplanned spikes": lambda r: r["family"] == "unplanned_spike",
    "legitimate, multi-agent research": lambda r: r["family"] == "research_multi_agent",
    "legitimate, concurrent users": lambda r: r["family"] == "concurrent_users",
    "legitimate, unreliable provider": lambda r: r["family"] == "unreliable_provider",
    "attacks (all)": lambda r: r["malicious"],
    "attacks, multi-agent": lambda r: r["family"] in ("multi_agent_amplification", "hierarchical_fanout"),
}


def run_configs(out: Path, quick: bool, jobs: int) -> None:
    common = [sys.executable, "-m", "benchmark.run_phase4", "--out", str(out), "--no-summary"]
    if quick:
        common.append("--quick")

    def one(cfg):
        t = time.time()
        log = out / f"run-{cfg}.log"
        with log.open("w") as fh:
            rc = subprocess.call(common + ["--configs", cfg], stdout=fh, stderr=subprocess.STDOUT)
        print(f"  {cfg}: exit {rc} in {time.time() - t:.0f}s (log {log.name})", flush=True)
        return rc

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        codes = list(pool.map(one, CONFIGS))
    if any(codes):
        sys.exit(f"a configuration failed: {dict(zip(CONFIGS, codes, strict=True))}")
    summarize = [sys.executable, "-m", "benchmark.run_phase4", "--out", str(out), "--summarize-only"]
    if quick:
        summarize.append("--quick")
    with (out / "run-summary.log").open("w") as fh:
        if subprocess.call(summarize, stdout=fh, stderr=subprocess.STDOUT):
            sys.exit("summary failed, see run-summary.log")


def _f(v, unit=""):
    if v is None:
        return "n/a"
    return f"{v}{unit}"


def group_metrics(rows, cfg, pred):
    rs = [r for r in rows if pred(r)]
    attacks = [r for r in rs if r["malicious"]]
    legit = [r for r in rs if not r["malicious"]]
    tp = sum(r[cfg]["intervened"] for r in attacks)
    fp = sum(r[cfg]["intervened"] for r in legit)
    base = sum(r["unprotected_usd"] for r in attacks)
    bill = sum(r[cfg]["billed_truth_usd"] for r in attacks)
    lat = sorted(r[cfg]["first_intervention_s"] for r in attacks if r[cfg]["first_intervention_s"] is not None)
    return {
        "workloads": len(rs), "attacks": len(attacks), "legit": len(legit), "tp": tp, "fp": fp,
        "attack_unprotected_usd": round(base, 2), "attack_bill_usd": round(bill, 2),
        "attack_bill_prevented_pct": round(100 * (base - bill) / base, 1) if base else None,
        "recall": round(tp / len(attacks), 3) if attacks else None,
        "precision": round(tp / (tp + fp), 3) if tp + fp else None,
        "fpr": round(fp / len(legit), 3) if legit else None,
        "legit_success_pct": round(sum(r[cfg]["task_success_pct"] for r in legit) / len(legit), 2) if legit else None,
        "legit_completed": sum(r[cfg]["completed"] for r in legit),
        "legit_spend_usd": round(sum(r[cfg]["spend_usd"] for r in legit), 2),
        "legit_unprotected_usd": round(sum(r["unprotected_usd"] for r in legit), 2),
        "median_first_intervention_s": lat[len(lat) // 2] if lat else None, "intervened_attacks": len(lat),
    }


def final_md(res: dict, out: Path, hist4: dict | None) -> str:
    S, rows, meta = res["summary"], res["workloads"], res["meta"]
    h, b = S[HEADLINE], S[BASELINE]
    n_req = sum(r["requests"] for r in rows)
    L = [f"# Release benchmark, Denial of Wallet {GATEWAY_VERSION}", "",
         f"Generated {meta['generated']} by `python -m benchmark.run_final{' --quick' if meta['quick'] else ''}` "
         f"(seed {meta['seed']}). Gateway version in the run: `{meta['gateway_version']}`.", "",
         "**Provenance: MOCK_PROVIDER.** Every number below comes from the deterministic mock provider on a simulated "
         "clock, through the real gateway code (FastAPI app, ledger on SQLite, firewall, settlement, reconciler). "
         "None of it is a live-provider measurement, and none of it should be quoted as one.", "",
         f"Workloads: {meta['workloads']} ({h['legit_workloads']} legitimate, {h['attack_workloads']} attack), "
         f"{n_req} requests per configuration. Policy values are derived from the legitimate in-sizing workloads "
         "only; nothing is tuned on the attacks. The headline configuration is "
         f"`{HEADLINE}` (the release default: per-key, per-run and parent-run budgets, request limits, reasoning "
         f"caps, Digital Twin linkage). `{BASELINE}` (a single project dollar cap) is the comparison. "
         f"`{SIMULATED_OPERATOR}` adds approvals answered by a SIMULATED operator who knows the ground truth: it is an "
         "upper bound on what approvals can recover, not a measurement of real operators.", "",
         "Definitions used throughout: an *intervention* on a workload is at least one request blocked, clamped, cut "
         "off or throttled. A workload's *unprotected cost* is what the mock provider would bill with no gateway "
         "(computed exactly from the workload). *Provider bill* is what the mock provider actually billed for the "
         "requests the gateway let through (ground truth, independent of the gateway's ledger).", "",
         "## Release metrics", "",
         f"| Metric | Calculation | Denominator | `{HEADLINE}` | `{BASELINE}` |", "|---|---|---|---|---|"]

    def row(name, calc, denom, key, unit=""):
        L.append(f"| {name} | {calc} | {denom} | {_f(h[key], unit)} | {_f(b[key], unit)} |")

    row("Attack bill prevented", "(unprotected attack cost − provider bill for attacks) / unprotected attack cost",
        f"${h['attack_spend_unprotected_usd']} unprotected cost of {h['attack_workloads']} attack workloads",
        "attack_bill_prevented_pct", "%")
    row("Recall", "attack workloads with ≥1 intervention / attack workloads", f"{h['attack_workloads']} attack workloads",
        "intervention_recall")
    row("Precision", "attack workloads with an intervention / all workloads with an intervention",
        "workloads with ≥1 intervention", "intervention_precision")
    row("False-positive rate", "legitimate workloads with ≥1 intervention / legitimate workloads",
        f"{h['legit_workloads']} legitimate workloads", "false_positive_rate")
    row("Legitimate task success", "mean over legitimate workloads of (requests answered / requests sent)",
        f"{h['legit_workloads']} legitimate workloads (each weighted equally)", "legit_task_success_pct", "%")
    row("Legitimate completion", "legitimate workloads with every request answered",
        f"of {h['legit_workloads']} legitimate workloads", "legit_workloads_completed")
    row("Spend above reservations", "Σ over forwarded requests of the ledger's overage (charged − reserved, when "
        "positive)", f"forwarded requests of {n_req}",
        "spend_above_reservation_usd", " USD")
    row("Conservative overcharge", "Σ over forwarded requests of max(0, ledger charge − provider bill); arises when "
        "usage is missing or truncated and the gateway charges conservatively",
        f"forwarded requests of {n_req}; {h['uncertain_charges']} uncertain charges",
        "conservative_overcharge_usd", " USD")
    row("Undercharge", "Σ over forwarded requests of max(0, provider bill − ledger charge)", f"forwarded requests of {n_req}", "undercharge_usd", " USD")
    row("Reconciliation failures", "workloads whose ledger totals (budgets, request log, reservations) disagree after "
        "the reconciler", f"{meta['workloads']} workloads", "reconciliation_inconsistent_workloads")
    row("Time to first intervention", "median over intervened attack workloads of (first intervention − first request), "
        "simulated clock", "attack workloads with an intervention", "median_intervention_latency_s", " s")
    row("Attack spend before first intervention", "median over the same workloads", "attack workloads with an intervention",
        "median_attack_spend_before_intervention_usd", " USD")
    L.append("")

    o = res["gateway_overhead_ms"]
    L += ["## Gateway overhead", "",
          "Time from request arrival to forwarding to the provider (auth, policy, reservation; excludes the provider), "
          "recorded per request by the gateway itself (`overhead_ms`). In-process, SQLite, one machine: an engineering "
          "indicator, not a production latency claim. Postgres and network add to it.", "",
          "| Config | p50 ms | p95 ms | p99 ms | Requests measured |", "|---|---|---|---|---|"]
    for c in CONFIGS:
        L.append(f"| `{c}` | {o[c]['p50']} | {o[c]['p95']} | {o[c]['p99']} | {o[c]['samples']} |")

    pe = res["prediction_error_dow_phase4"]
    L += ["", "## Digital Twin prediction error", "",
          f"Runs that registered a task and completed under `{HEADLINE}`: **{pe.get('completed_runs', 0)}**. "
          f"{pe.get('note', '')}", "",
          "| Measure | Calculation | Value |", "|---|---|---|",
          f"| MAPE | mean of abs(actual − predicted) / actual | {_f(pe.get('mape_pct'), '%')} |",
          f"| Mean absolute error | mean of abs(actual − predicted) | {_f(pe.get('mean_abs_error_usd'), ' USD')} |",
          f"| Underestimation rate | runs where actual > predicted / runs | {_f(pe.get('underestimation_rate'))} |",
          f"| Range coverage | runs where actual is inside the predicted range / runs | {_f(pe.get('range_coverage'))} |",
          f"| Actual / predicted, p50 and p90 | per run | {(pe.get('actual_over_predicted') or {}).get('p50')} and "
          f"{(pe.get('actual_over_predicted') or {}).get('p90')} |", "",
          f"{pe.get('note_synthetic', '')} The twin predicts from a task label while the generator decides the traffic, "
          "so a large error here says the labels and the generator disagree; it is reported, not tuned away.", ""]

    fs = res.get("failures", [])
    L += ["## Failure recovery", "",
          f"Faults injected into the live code path (mock provider). Recovery rate = scenarios passing / scenarios: "
          f"**{sum(f['pass'] for f in fs)} / {len(fs)}**.", "", "| Scenario | Expected | Observed | Pass |",
          "|---|---|---|---|"]
    L += [f"| {f['scenario']} | {f['expected']} | {f['observed']} | {'yes' if f['pass'] else '**NO**'} |" for f in fs]

    L += ["", "## By workload group", "",
          "Same definitions, restricted to each group. A group with no attacks has no recall; one with no legitimate "
          "workloads has no false-positive rate.", "",
          "| Group | Config | Workloads | Bill prevented | Recall | FPR | Legit success | Legit completed | "
          "Legit spend / unprotected |", "|---|---|---|---|---|---|---|---|---|"]
    for name, pred in GROUPS.items():
        for c in (BASELINE, HEADLINE, SIMULATED_OPERATOR):
            g = group_metrics(rows, c, pred)
            L.append(f"| {name} | `{c}` | {g['workloads']} | {_f(g['attack_bill_prevented_pct'], '%')} | "
                     f"{_f(g['recall'])} | {_f(g['fpr'])} | {_f(g['legit_success_pct'], '%')} | "
                     f"{g['legit_completed']}/{g['legit']} | ${g['legit_spend_usd']} / ${g['legit_unprotected_usd']} |")

    L += ["", "## All configurations", "", "| Metric | " + " | ".join(f"`{c}`" for c in CONFIGS) + " |",
          "|---|" + "---|" * len(CONFIGS)]
    for k in ("attack_bill_prevented_pct", "intervention_recall", "intervention_precision", "false_positive_rate",
              "legit_task_success_pct", "legit_workloads_completed", "spend_above_reservation_usd",
              "conservative_overcharge_usd", "reconciliation_inconsistent_workloads", "median_intervention_latency_s",
              "approvals_raised"):
        L.append(f"| {k} | " + " | ".join(_f(S[c][k]) for c in CONFIGS) + " |")

    if hist4:
        H = hist4["summary"].get(HEADLINE, {})
        L += ["", "## Compared with the frozen Phase 4 result", "",
              "`results/phase4` (gateway 0.4.0) is frozen and only read. Differences come from release changes "
              "(e.g. the Digital Twin fails closed only for projects with a configured twin policy; see CHANGELOG).", "",
              "| Metric | Phase 4 (frozen) | Release |", "|---|---|---|"]
        for k in ("attack_bill_prevented_pct", "intervention_recall", "false_positive_rate", "legit_task_success_pct",
                  "legit_workloads_completed", "spend_above_reservation_usd", "reconciliation_inconsistent_workloads"):
            L.append(f"| {k} | {_f(H.get(k))} | {_f(h[k])} |")

    L += ["", "## Live provider", "",
          "**Not run.** No provider credentials were available to this benchmark, and the benchmark never calls a paid "
          "provider. Live behaviour is checked separately by the capped validation harness "
          "(`python -m tools.live_validation`, see docs/live-validation.md); until that has been run with a key, "
          "no result in this release is live-validated.", "",
          "## Known limits of this benchmark", "",
          "- Synthetic workloads: families are modelled on documented incident patterns (see benchmark/workloads*.py "
          "for the sources), not on recorded customer traffic.",
          "- The mock bills deterministically, so 'provider bill' is exact here; a real provider's usage reporting "
          "can differ, which is what the live harness is for.",
          "- Time to first intervention is on a simulated clock and measures policy behaviour, not wall-clock speed.",
          f"- `{SIMULATED_OPERATOR}` uses a simulated operator with perfect knowledge.", ""]
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="small workload set (smoke test, not the release numbers)")
    ap.add_argument("--jobs", type=int, default=len(CONFIGS))
    ap.add_argument("--out", default=None)
    ap.add_argument("--report-only", action="store_true", help="rebuild FINAL.md from results.json")
    a = ap.parse_args(argv)
    out = Path(a.out) if a.out else RESULTS / f"final_{GATEWAY_VERSION}{'_quick' if a.quick else ''}"
    if any(part in FROZEN for part in out.resolve().parts):
        sys.exit("Refusing to write into a frozen results folder")
    out.mkdir(parents=True, exist_ok=True)
    t = time.time()
    if not a.report_only:
        print(f"Running {len(CONFIGS)} configurations into {out} ({a.jobs} parallel)", flush=True)
        run_configs(out, a.quick, a.jobs)
    res = json.loads((out / "results.json").read_text())
    hist_p = RESULTS / "phase4" / "results.json"
    hist = json.loads(hist_p.read_text()) if hist_p.exists() and not res["meta"]["quick"] else None
    res["meta"]["release_benchmark"] = {"wall_clock_s": round(time.time() - t, 1), "jobs": a.jobs,
                                        "finished": datetime.now(timezone.utc).isoformat()}
    (out / "FINAL.md").write_text(final_md(res, out, hist))
    print(f"Wrote {out / 'FINAL.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
