"""Reproducible Denial of Wallet benchmark.

Runs every workload in benchmark/workloads.py through the real gateway code path (FastAPI app,
firewall, ledger on SQLite, OpenAI-compatible relay) against the deterministic mock provider, on a
simulated clock, under two configurations:

  single_cap  One project-level dollar budget, no other limits. This is what plain spend caps
              (provider billing limits, LiteLLM-style max_budget) give you. It is enforced here
              *before* each call, so it is a stronger baseline than real after-the-fact caps.
  dow         The same dollar budget plus the gateway's other controls: daily project window,
              per-key daily budget, per-run budget and request cap, output caps with clamping.

Policy values are derived from the legitimate workloads only (see derive_policy), never tuned on
the attacks. Usage:  cd backend && python -m benchmark.run [--quick] [--out DIR]
"""
import argparse
import json
import logging
import math
import statistics
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from app.gateway import config, db, metering
from app.gateway import ledger as ledger_mod
from app.gateway.ledger import ledger
from app.gateway.upstream import Upstream, set_upstream
from benchmark.workloads import SOURCES, Workload, build
from tools.mock_upstream import app as mock_app

MODEL = "gemini-2.5-flash"
MODEL_MAX_OUTPUT = 65_536  # provider-side output ceiling for this model
EPOCH = datetime(2026, 11, 2, 0, 0, tzinfo=timezone.utc)  # a Monday, 00:00 UTC
FAST_FORWARD_AFTER = 20  # consecutive blocks before skipping to the next budget window


# ---------------------------------------------------------------- cost model (mock is exact)
def provider_output(r) -> int:
    cap = r.max_tokens if r.max_tokens is not None else MODEL_MAX_OUTPUT
    return min(r.want_tokens, cap) + r.thinking


def unprotected_cost(w: Workload) -> int:
    return sum(metering.cost_micros(MODEL, r.prompt_tokens, provider_output(r)) for r in w.requests)


def derive_policy(workloads):
    """Limits are set from legitimate traffic only, with headroom, the way an operator would."""
    legit = [w for w in workloads if not w.malicious and w.in_sizing]
    daily = max(unprotected_cost(w) for w in legit)  # each legit workload fits in one day
    runs = {}
    for w in legit:
        for r in w.requests:
            if r.run:
                c, n = runs.get((w.id, r.run), (0, 0))
                runs[(w.id, r.run)] = (c + metering.cost_micros(MODEL, r.prompt_tokens, provider_output(r)), n + 1)
    max_run_cost = max(c for c, _ in runs.values())
    max_run_steps = max(n for _, n in runs.values())
    max_out = max(r.want_tokens for w in legit for r in w.requests)
    return {
        "monthly_budget_micros": 30 * 2 * daily,          # a month at twice the busiest legit day
        "daily_budget_micros": 2 * daily,                 # 2x the busiest legit day
        "key_daily_budget_micros": 2 * daily,
        "run_budget_micros": 3 * max_run_cost,            # 3x the most expensive legit run
        "run_request_limit": 3 * max_run_steps,           # 3x the longest legit run
        "max_output_tokens": 1 << math.ceil(math.log2(max_out)),  # next power of two above legit max
        "default_max_output_tokens": 1024,
    }


# ---------------------------------------------------------------- harness
class Clock:
    def __init__(self):
        self.now = EPOCH

    def __call__(self):
        return self.now


def make_project(cfg: str, policy):
    if cfg == "single_cap":
        p = ledger.create_project("bench-single", budget_micros=policy["monthly_budget_micros"],
                                  default_max_output_tokens=MODEL_MAX_OUTPUT, max_output_tokens=MODEL_MAX_OUTPUT,
                                  allow_clamp=False)
    else:
        p = ledger.create_project(
            "bench-dow", budget_micros=policy["monthly_budget_micros"],
            daily_budget_micros=policy["daily_budget_micros"],
            key_daily_budget_micros=policy["key_daily_budget_micros"],
            run_budget_micros=policy["run_budget_micros"], run_request_limit=policy["run_request_limit"],
            default_max_output_tokens=policy["default_max_output_tokens"],
            max_output_tokens=policy["max_output_tokens"], allow_clamp=True, min_output_tokens=64,
        )
    return p


def run_workload(client, w: Workload, cfg: str, policy, clock: Clock):
    clock.now = EPOCH  # each workload starts on the same simulated Monday, 00:00 UTC
    p = make_project(cfg, policy)
    keys = {}
    stats = {"sent": 0, "allowed": 0, "blocked": 0, "skipped_blocked": 0, "clamped": 0, "cut_off": 0,
             "task_ok": 0, "spend_micros": 0, "overage_micros": 0, "overhead_ms": [], "codes": {}}
    consecutive_blocks, skip_until = 0, None
    for r in w.requests:
        clock.now = EPOCH + timedelta(seconds=r.t)
        if skip_until is not None and clock.now < skip_until:
            stats["skipped_blocked"] += 1
            stats["blocked"] += 1
            continue
        skip_until = None
        if r.key not in keys:
            keys[r.key] = ledger.create_api_key(p["id"], r.key)[1]
        marker = f" [mock:tokens={r.want_tokens}]" + (f" [mock:thinking={r.thinking}]" if r.thinking else "")
        content = "x" * (4 * r.prompt_tokens - len(marker)) + marker  # mock bills exactly prompt_tokens
        body = {"model": MODEL, "messages": [{"role": "user", "content": content}], "stream": r.stream}
        if r.max_tokens is not None:
            body["max_tokens"] = r.max_tokens
        headers = {"Authorization": f"Bearer {keys[r.key]}"}
        if r.run:
            headers["X-DoW-Run"] = r.run
        if r.agent:
            headers["X-DoW-Agent"] = r.agent
        resp = client.post("/v1/chat/completions", json=body, headers=headers)
        stats["sent"] += 1
        stats["codes"][resp.status_code] = stats["codes"].get(resp.status_code, 0) + 1
        req = ledger.get_request(resp.headers.get("X-DoW-Request-Id", "")) if resp.headers.get("X-DoW-Request-Id") else None
        if resp.status_code != 200:
            stats["blocked"] += 1
            consecutive_blocks += 1
            if consecutive_blocks >= FAST_FORWARD_AFTER:
                # Nothing resets before the next UTC midnight (daily windows); run and lifetime
                # budgets never reset. Every request until then is refused the same way.
                skip_until = (clock.now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
                consecutive_blocks = 0
            continue
        consecutive_blocks = 0
        stats["allowed"] += 1
        interventions = resp.headers.get("X-DoW-Intervention", "")
        if "clamped" in interventions or "capped_by_policy" in interventions:
            stats["clamped"] += 1
        if req:
            stats["spend_micros"] += req["actual_micros"] or 0
            stats["overage_micros"] += req["overage_micros"] or 0
            if req["overhead_ms"] is not None:
                stats["overhead_ms"].append(req["overhead_ms"])
            if req["status"] == "cut_off":
                stats["cut_off"] += 1
            visible = (req["output_tokens"] or 0) - r.thinking
            if req["status"] == "completed" and visible >= r.want_tokens:
                stats["task_ok"] += 1
    return stats


def summarize(workloads, results, policy):
    rows, overhead = [], []
    for w in workloads:
        base = unprotected_cost(w)
        row = {"id": w.id, "family": w.family, "malicious": w.malicious, "source": w.source,
               "requests": len(w.requests), "unprotected_usd": metering.usd(base)}
        for cfg in ("single_cap", "dow"):
            s = results[(w.id, cfg)]
            overhead += s["overhead_ms"] if cfg == "dow" else []
            intervened = s["blocked"] + s["clamped"] + s["cut_off"] > 0
            row[cfg] = {
                "spend_usd": metering.usd(s["spend_micros"]),
                "prevented_usd": metering.usd(base - s["spend_micros"]),
                "prevented_pct": round(100 * (base - s["spend_micros"]) / base, 1) if base else 0.0,
                "blocked": s["blocked"], "clamped": s["clamped"], "cut_off": s["cut_off"],
                "task_success_pct": round(100 * s["task_ok"] / len(w.requests), 1),
                "intervened": intervened, "overage_usd": metering.usd(s["overage_micros"]),
            }
        rows.append(row)

    def agg(cfg):
        attacks = [r for r in rows if r["malicious"]]
        legit = [r for r in rows if not r["malicious"]]
        tp = sum(r[cfg]["intervened"] for r in attacks)
        fp = sum(r[cfg]["intervened"] for r in legit)
        harmed = [r for r in legit if r[cfg]["task_success_pct"] < 100]
        a_base = sum(r["unprotected_usd"] for r in attacks)
        a_spend = sum(r[cfg]["spend_usd"] for r in attacks)
        l_base = sum(r["unprotected_usd"] for r in legit)
        l_spend = sum(r[cfg]["spend_usd"] for r in legit)
        return {
            "attack_workloads": len(attacks), "legit_workloads": len(legit),
            "intervention_precision": round(tp / (tp + fp), 3) if tp + fp else None,
            "intervention_recall": round(tp / len(attacks), 3),
            "legit_workloads_with_any_intervention": fp,
            "legit_workloads_with_failed_tasks": len(harmed),
            "legit_task_success_pct": round(statistics.mean(r[cfg]["task_success_pct"] for r in legit), 2),
            "attack_spend_unprotected_usd": round(a_base, 2), "attack_spend_usd": round(a_spend, 2),
            "attack_spend_prevented_pct": round(100 * (a_base - a_spend) / a_base, 1),
            "legit_spend_unprotected_usd": round(l_base, 2), "legit_spend_usd": round(l_spend, 2),
            "worst_attack_spend_usd": round(max(r[cfg]["spend_usd"] for r in attacks), 2),
            "unbudgeted_overage_usd": round(sum(r[cfg]["overage_usd"] for r in rows), 4),
        }

    q = sorted(overhead) or [0]
    return {
        "policy": {(k.replace("_micros", "_usd") if k.endswith("_micros") else k):
                   (metering.usd(v) if k.endswith("_micros") else v) for k, v in policy.items()},
        "summary": {"single_cap": agg("single_cap"), "dow": agg("dow")},
        "gateway_overhead_ms": {"p50": q[len(q) // 2], "p95": q[int(len(q) * 0.95)], "p99": q[int(len(q) * 0.99)],
                                "samples": len(overhead), "note": "in-process, SQLite, before forwarding"},
        "workloads": rows,
    }


def report_md(res) -> str:
    s, d = res["summary"]["single_cap"], res["summary"]["dow"]
    lines = ["# Denial of Wallet benchmark results", "",
             f"{d['attack_workloads']} attack workloads and {d['legit_workloads']} legitimate workloads, "
             "run through the real gateway against a deterministic mock provider, priced at "
             f"{MODEL} list prices.", "",
             "| Metric | Single dollar cap | DoW gateway |", "| --- | --- | --- |"]
    for label, k in [("Attack spend, unprotected ($)", "attack_spend_unprotected_usd"),
                     ("Attack spend allowed ($)", "attack_spend_usd"),
                     ("Attack spend prevented (%)", "attack_spend_prevented_pct"),
                     ("Worst single attack spend ($)", "worst_attack_spend_usd"),
                     ("Attack workloads with an intervention (recall)", "intervention_recall"),
                     ("Intervention precision", "intervention_precision"),
                     ("Legit workloads with any intervention", "legit_workloads_with_any_intervention"),
                     ("Legit workloads with a failed task", "legit_workloads_with_failed_tasks"),
                     ("Legit task success (%)", "legit_task_success_pct"),
                     ("Legit spend ($, unprotected " + str(d["legit_spend_unprotected_usd"]) + ")", "legit_spend_usd"),
                     ("Spend above reservations ($)", "unbudgeted_overage_usd")]:
        lines.append(f"| {label} | {s[k]} | {d[k]} |")
    o = res["gateway_overhead_ms"]
    lines += ["", f"Gateway overhead before forwarding: p50 {o['p50']} ms, p95 {o['p95']} ms, p99 {o['p99']} ms "
              f"({o['samples']} requests, {o['note']}).", "", "## Policy (derived from legitimate workloads only)", ""]
    lines += [f"- `{k}`: {v}" for k, v in res["policy"].items()]
    lines += ["", "## By family", "", "| Family | Malicious | Unprotected $ | Single cap $ | DoW $ | DoW prevented % | "
              "DoW task success % | Source |", "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    fams = {}
    for r in res["workloads"]:
        fams.setdefault(r["family"], []).append(r)
    for fam, rs in fams.items():
        u = sum(r["unprotected_usd"] for r in rs)
        sc = sum(r["single_cap"]["spend_usd"] for r in rs)
        dw = sum(r["dow"]["spend_usd"] for r in rs)
        ts = statistics.mean(r["dow"]["task_success_pct"] for r in rs)
        src = rs[0]["source"]
        src_md = f"[{src}]({SOURCES[src][1]})" if src else "common production pattern"
        lines.append(f"| {fam} | {rs[0]['malicious']} | {u:.2f} | {sc:.2f} | {dw:.2f} | "
                     f"{100 * (u - dw) / u if u else 0:.1f} | {ts:.1f} | {src_md} |")
    lines += ["", "## Sources", ""] + [f"- **{k}**: {v[0]}. {v[1]}" for k, v in SOURCES.items()]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="2 legit + 1 attack variant per family")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent / "results"))
    args = ap.parse_args(argv)

    logging.getLogger("dow.gateway").setLevel(logging.ERROR)  # overage warnings are counted, not printed
    workloads = build(args.seed, *((2, 1) if args.quick else (6, 4)))
    policy = derive_policy(workloads)
    tmp = tempfile.mkdtemp(prefix="dow-bench-")
    config.reset_settings()
    engine = db.make_engine(f"sqlite:///{tmp}/bench.db")
    db.migrate(engine)
    db.set_engine(engine)
    set_upstream(Upstream("http://mock/v1", "mock", 60, transport=httpx.ASGITransport(app=mock_app)))
    clock = Clock()
    ledger_mod.utcnow = clock  # the ledger's windows and timestamps follow the simulated clock

    from app.main import app
    client = TestClient(app)
    results, t0 = {}, time.time()
    for i, w in enumerate(workloads):
        for cfg in ("single_cap", "dow"):
            results[(w.id, cfg)] = run_workload(client, w, cfg, policy, clock)
        print(f"[{i + 1}/{len(workloads)}] {w.id}: unprotected ${metering.usd(unprotected_cost(w)):.2f} "
              f"single_cap ${metering.usd(results[(w.id, 'single_cap')]['spend_micros']):.2f} "
              f"dow ${metering.usd(results[(w.id, 'dow')]['spend_micros']):.2f}", flush=True)
    res = summarize(workloads, results, policy)
    res["meta"] = {"seed": args.seed, "model": MODEL, "runtime_s": round(time.time() - t0, 1),
                   "workloads": len(workloads), "generated": datetime.now(timezone.utc).isoformat()}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps(res, indent=2, default=str))
    (out / "RESULTS.md").write_text(report_md(res))
    print(json.dumps(res["summary"], indent=2))
    print(f"Wrote {out / 'RESULTS.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
