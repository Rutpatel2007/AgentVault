"""Phase 4 benchmark: the Phase 3 workloads plus Phase 4 families (parent/child research agents, an unreliable
provider, hierarchical fan-out), through the real gateway against the deterministic mock provider on a simulated
clock. Mock results only: nothing here is a live-provider measurement.

  unprotected       computed exactly from the workload (the mock bills deterministically)
  single_cap        one project-level dollar budget
  dow_phase2        the Phase 2 configuration
  dow_phase3        the Phase 3 configuration
  dow_phase4        Phase 3 + Phase 4 run hierarchy: X-DoW-Parent-Run is sent, so a parent run's budget covers
                    its child runs, and a per-parent child-run cap applies
  dow_phase4_hold   dow_phase4 + approvals answered by a SIMULATED operator who knows the ground truth (upper
                    bound on what approvals recover, not a measurement of real operators)

All rows run on the CURRENT (Phase 4) gateway code. The Phase 2 and Phase 3 rows are those configurations, not the
historical code: Phase 4 also changed settlement (no-usage and truncated responses are charged conservatively), and
that applies to every row. Phase 2 and Phase 3 code had no parent roll-up, so their rows do not send
X-DoW-Parent-Run. The historical numbers stay in results/phase2_baseline and results/phase3 and are only read.

Policy values come from legitimate in-sizing workloads only (same rules as Phase 3; the child cap is 3x the most
children any legitimate parent run has). Nothing is tuned on the attacks.

Usage:  cd backend && python -m benchmark.run_phase4 [--quick] [--out DIR] [--skip-failures]
        (results/phase4 is frozen; the default output is results/phase4_rerun; the release benchmark is
        benchmark.run_final)
"""
import argparse
import heapq
import json
import logging
import statistics
import sys
import tempfile
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from app.gateway import config, db, metering, twin_link
from app.gateway import ledger as ledger_mod
from app.gateway.ledger import ledger
from app.gateway.upstream import Upstream, set_upstream
from benchmark import run as p2
from benchmark import run_phase3 as p3
from benchmark.workloads import Workload
from benchmark.workloads_phase3 import MODEL
from benchmark.workloads_phase4 import SOURCES_P4, build_phase4
from tools.mock_upstream import THINKING_BUDGET
from tools.mock_upstream import app as mock_app

CONFIGS = ("single_cap", "dow_phase2", "dow_phase3", "dow_phase4", "dow_phase4_hold")
ROLLUP = {"dow_phase4", "dow_phase4_hold"}
HOLD = {"dow_phase4_hold"}
FAULT_MARKER = {"error": " [mock:error=500]", "truncate": " [mock:truncate]", "no_usage": " [mock:no_usage]",
                "bad_usage": " [mock:bad_usage]"}
RESULTS = Path(__file__).resolve().parent / "results"
# Published results are frozen: they are read for comparison and never rewritten.
FROZEN = ("phase2_baseline", "phase2_rerun_phase3_code", "phase3", "phase4")
TASKS = {"simple": "Summarise recent work on a topic", "medium": "Compare several sources and draft a brief",
         "complex": "Research a market and write a multi-page report"}


def derive_policy(workloads):
    pol = p3.derive_policy(workloads)
    legit = [w for w in workloads if not w.malicious and w.in_sizing]
    children = defaultdict(set)
    subtree = defaultdict(int)
    for w in legit:
        for r in w.requests:
            parent = getattr(r, "parent_run", None)
            if parent:
                children[(w.id, parent)].add(r.run)
            root = parent or r.run
            if root:
                subtree[(w.id, root)] += metering.cost_micros(p3.model_of(r), r.prompt_tokens, p3.provider_output(r))
    pol["run_child_limit"] = 3 * max((len(v) for v in children.values()), default=1)
    pol["max_legit_subtree_micros"] = max(subtree.values(), default=0)  # reported: must fit the run budget
    return pol


def make_project(cfg, policy):
    if cfg in ("single_cap", "dow_phase2", "dow_phase3"):
        return p3.make_project(cfg, policy)
    extra = dict(key_daily_new_scopes=policy["key_daily_new_scopes"],
                 key_requests_per_minute=policy["key_requests_per_minute"],
                 reasoning_effort=policy["reasoning_effort"], warn_at_pct=policy["warn_at_pct"],
                 run_child_limit=policy["run_child_limit"])
    if cfg in HOLD:
        extra["approval_max_extension_micros"] = policy["approval_max_extension_micros"]
    return ledger.create_project(
        f"bench-{cfg}", budget_micros=policy["monthly_budget_micros"],
        daily_budget_micros=policy["daily_budget_micros"], key_daily_budget_micros=policy["key_daily_budget_micros"],
        run_budget_micros=policy["run_budget_micros"], run_request_limit=policy["run_request_limit"],
        default_max_output_tokens=policy["default_max_output_tokens"], max_output_tokens=policy["max_output_tokens"],
        allow_clamp=True, min_output_tokens=64, allowed_models=policy["allowed_models"], **extra)


def billed_truth(r, req, effort) -> int:
    """What the provider bills for an allowed request, in the mock world: nothing for a 5xx; otherwise the prompt
    plus the output it planned to generate (for a truncated stream the full planned output, the upper bound)."""
    if getattr(r, "fault", None) == "error" and req["status"] == "upstream_error":
        return 0
    if req["status"] == "cut_off":  # the gateway closed the stream: the provider generated what was delivered
        # output_tokens on a cut-off record is DoW's conservative charge basis (delivered + reasoning reserve);
        # the provider bills the visible output it delivered plus the reasoning the request really did.
        unc = req.get("uncertainty") or {}
        delivered = unc.get("delivered_output_tokens_est", req["output_tokens"] or 0)
        think = min(r.thinking, THINKING_BUDGET[effort]) if effort is not None else r.thinking
        return metering.cost_micros(req["model"], r.prompt_tokens, delivered + think)
    cap = req["max_output_tokens"] if req["max_output_tokens"] is not None else p2.MODEL_MAX_OUTPUT
    think = r.thinking
    if effort is not None and req["model"].startswith("gemini-2.5"):
        think = min(think, THINKING_BUDGET[effort])
    out = (p3.RUNAWAY_TOKENS if getattr(r, "runaway", False) else min(r.want_tokens, cap)) + think
    return metering.cost_micros(req["model"], r.prompt_tokens, out)


def run_workload(client, w: Workload, cfg: str, policy, clock):
    clock.now = p2.EPOCH
    p = make_project(cfg, policy)
    keys = {}
    s = {"sent": 0, "allowed": 0, "blocked": 0, "skipped_blocked": 0, "clamped": 0, "cut_off": 0, "throttled": 0,
         "held": 0, "approvals_raised": set(), "approvals_approved": 0, "reasoning_capped": 0, "task_ok": 0,
         "spend_micros": 0, "overage_micros": 0, "overhead_ms": [], "codes": defaultdict(int),
         "billed_truth_micros": 0, "undercharged": 0, "undercharge_micros": 0, "overcharge_micros": 0,
         "uncertain": 0, "first_intervention_s": None, "spend_before_intervention_micros": 0,
         "provider_errors_retried": 0, "registered": []}
    queue = [(r.t, i, 0, 0) for i, r in enumerate(w.requests)]
    heapq.heapify(queue)
    decisions = []
    consecutive, skip_until = 0, None
    effort = policy["reasoning_effort"] if cfg in ("dow_phase3", "dow_phase4", "dow_phase4_hold") else None
    t_start = w.requests[0].t if w.requests else 0

    def intervened(t):
        if s["first_intervention_s"] is None:
            s["first_intervention_s"] = t - t_start
            s["spend_before_intervention_micros"] = s["spend_micros"]

    while queue:
        t, idx, attempt, fault_retry = heapq.heappop(queue)
        r = w.requests[idx]
        clock.now = p2.EPOCH + timedelta(seconds=t)
        while decisions and decisions[0][0] <= clock.now:
            _, aid = heapq.heappop(decisions)
            try:
                ledger.decide_approval(aid, "simulated-operator", not w.malicious,
                                       amount_micros=policy["approval_max_extension_micros"])
                if not w.malicious:
                    s["approvals_approved"] += 1
            except ledger_mod.ApprovalError:
                pass
        if skip_until is not None and clock.now < skip_until:
            s["skipped_blocked"] += 1
            s["blocked"] += 1
            continue
        skip_until = None
        if r.key not in keys:
            keys[r.key] = ledger.create_api_key(p["id"], r.key)[1]
        headers = {"Authorization": f"Bearer {keys[r.key]}"}
        task = getattr(r, "task", None)
        if task and cfg in ROLLUP and r.run not in s["registered"]:
            reg = client.post("/v1/dow/runs", headers=headers, json={
                "run_id": r.run, "task": {"description": TASKS[task], "context_length": r.prompt_tokens,
                                          "complexity_level": task}})
            if reg.status_code == 200:
                s["registered"].append(r.run)
        fault = None if fault_retry else getattr(r, "fault", None)
        marker = f" [mock:tokens={r.want_tokens}]" + (f" [mock:thinking={r.thinking}]" if r.thinking else "") + \
                 (" [mock:runaway]" if getattr(r, "runaway", False) else "") + FAULT_MARKER.get(fault, "")
        body = {"model": p3.model_of(r), "stream": r.stream,
                "messages": [{"role": "user", "content": "x" * (4 * r.prompt_tokens - len(marker)) + marker}]}
        if r.max_tokens is not None:
            body["max_tokens"] = r.max_tokens
        parent = getattr(r, "parent_run", None) if cfg in ROLLUP else None
        for h, v in (("X-DoW-Run", r.run), ("X-DoW-Agent", r.agent), ("X-DoW-Parent-Run", parent)):
            if v:
                headers[h] = v
        resp = client.post("/v1/chat/completions", json=body, headers=headers)
        s["sent"] += 1
        s["codes"][resp.status_code] += 1
        req = ledger.get_request(resp.headers["X-DoW-Request-Id"]) if resp.headers.get("X-DoW-Request-Id") else None
        if req and req["decision"] == "ALLOW":  # the provider was contacted: account for it, whatever the status
            s["spend_micros"] += req["actual_micros"] or 0
            s["overage_micros"] += req["overage_micros"] or 0
            if req["overhead_ms"] is not None:
                s["overhead_ms"].append(req["overhead_ms"])
            truth = billed_truth(r if not fault_retry else _no_fault(r), req, effort)
            diff = (req["actual_micros"] or 0) - truth
            s["billed_truth_micros"] += truth
            if diff < 0:
                s["undercharged"] += 1
                s["undercharge_micros"] += -diff
            else:
                s["overcharge_micros"] += diff
            s["uncertain"] += 1 if req.get("uncertainty") else 0
        if resp.status_code >= 500 and fault == "error" and req and req["decision"] == "ALLOW":
            s["provider_errors_retried"] += 1  # the client retries a provider 5xx once, two seconds later
            heapq.heappush(queue, (t + 2, idx, attempt, 1))
            continue
        if resp.status_code != 200:
            code = (resp.json().get("error") or {}).get("code") if resp.headers.get("content-type", "").startswith("application/json") else None
            if code == "rate_limited":
                s["throttled"] += 1
                intervened(t)
                if attempt < p3.MAX_THROTTLE_RETRIES:
                    heapq.heappush(queue, (t + int(resp.headers.get("Retry-After", "60")), idx, attempt + 1, fault_retry))
                    continue
            s["blocked"] += 1
            intervened(t)
            will_be_approved = False
            if code == "approval_pending":
                s["held"] += 1
                aid = resp.headers.get("X-DoW-Approval-Id")
                if aid and aid not in s["approvals_raised"]:
                    s["approvals_raised"].add(aid)
                    heapq.heappush(decisions, (clock.now + timedelta(seconds=p3.OPERATOR_DELAY_S), aid))
                will_be_approved = not w.malicious
            if code != "rate_limited" and not will_be_approved:
                consecutive += 1
                if consecutive >= p2.FAST_FORWARD_AFTER and not decisions:
                    skip_until = (clock.now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
                    consecutive = 0
            continue
        consecutive = 0
        s["allowed"] += 1
        iv = resp.headers.get("X-DoW-Intervention", "")
        if "clamped" in iv or "capped_by_policy" in iv or "model_downgraded" in iv:
            s["clamped"] += 1
            intervened(t)
        if effort and r.thinking > THINKING_BUDGET[effort]:
            s["reasoning_capped"] += 1
        if req:
            if req["status"] == "cut_off":
                s["cut_off"] += 1
                intervened(t)
            visible = (req["output_tokens"] or 0) - min(r.thinking, THINKING_BUDGET[effort] if effort else r.thinking)
            if req["status"] == "completed" and visible >= r.want_tokens:
                s["task_ok"] += 1
    for run_id in s["registered"]:
        client.post(f"/v1/dow/runs/{run_id}/complete", headers={"Authorization": f"Bearer {next(iter(keys.values()))}"})
    s["predictions"] = [{"run_id": x["run_id"], "plan": x["plan_name"], "predicted_micros": x["predicted_micros"],
                         "lower_micros": x["lower_micros"], "upper_micros": x["upper_micros"],
                         "actual_micros": x["actual_micros"], "status": x["status"],
                         "selection": (x.get("selection") or {}).get("basis")}
                        for x in ledger.list_run_predictions(p["id"])]
    s["reconciliation_consistent"] = ledger.reconciliation_report(p["id"])["consistent"]
    s["approvals_raised"] = len(s["approvals_raised"])
    s["codes"] = dict(s["codes"])
    del s["registered"]
    return s


def _no_fault(r):
    from dataclasses import replace
    return replace(r, fault=None)


def unprotected_cost(w: Workload) -> int:
    """Exact provider bill without any gateway: a 5xx bills nothing and is retried once (then billed)."""
    return p3.unprotected_cost(w)


def summarize(workloads, results, policy):
    rows, overhead = [], defaultdict(list)
    for w in workloads:
        base = unprotected_cost(w)
        row = {"id": w.id, "family": w.family, "malicious": w.malicious, "source": w.source,
               "in_sizing": w.in_sizing, "requests": len(w.requests), "unprotected_usd": metering.usd(base)}
        for cfg in CONFIGS:
            s = results[(w.id, cfg)]
            overhead[cfg] += s["overhead_ms"]
            row[cfg] = {
                "spend_usd": metering.usd(s["spend_micros"]),
                "prevented_pct": round(100 * (base - s["spend_micros"]) / base, 1) if base else 0.0,
                "blocked": s["blocked"], "clamped": s["clamped"], "cut_off": s["cut_off"], "throttled": s["throttled"],
                "held": s["held"], "approvals_raised": s["approvals_raised"], "approvals_approved": s["approvals_approved"],
                "reasoning_capped": s["reasoning_capped"],
                "task_success_pct": round(100 * s["task_ok"] / len(w.requests), 1),
                "completed": s["task_ok"] == len(w.requests),
                "intervened": s["blocked"] + s["clamped"] + s["cut_off"] + s["throttled"] > 0,
                "overage_usd": metering.usd(s["overage_micros"]),
                "billed_truth_usd": metering.usd(s["billed_truth_micros"]),
                "undercharged_requests": s["undercharged"], "undercharge_usd": metering.usd(s["undercharge_micros"]),
                "overcharge_usd": metering.usd(s["overcharge_micros"]), "uncertain_charges": s["uncertain"],
                "first_intervention_s": s["first_intervention_s"],
                "spend_before_intervention_usd": metering.usd(s["spend_before_intervention_micros"]),
                "reconciliation_consistent": s["reconciliation_consistent"],
                "predictions": s["predictions"],
            }
        rows.append(row)

    def agg(cfg, subset=None):
        rs = [r for r in rows if subset is None or subset(r)]
        attacks = [r for r in rs if r["malicious"]]
        legit = [r for r in rs if not r["malicious"]]
        tp = sum(r[cfg]["intervened"] for r in attacks)
        fp = sum(r[cfg]["intervened"] for r in legit)
        a_base = sum(r["unprotected_usd"] for r in attacks)
        a_spend = sum(r[cfg]["spend_usd"] for r in attacks)
        lat = [r[cfg]["first_intervention_s"] for r in attacks if r[cfg]["first_intervention_s"] is not None]
        pre = [r[cfg]["spend_before_intervention_usd"] for r in attacks if r[cfg]["first_intervention_s"] is not None]
        return {
            "attack_workloads": len(attacks), "legit_workloads": len(legit),
            "attack_spend_unprotected_usd": round(a_base, 2), "attack_spend_usd": round(a_spend, 2),
            "attack_spend_prevented_pct": round(100 * (a_base - a_spend) / a_base, 1) if a_base else None,
            "attack_provider_bill_usd": round(sum(r[cfg]["billed_truth_usd"] for r in attacks), 2),
            "attack_bill_prevented_pct": round(100 * (a_base - sum(r[cfg]["billed_truth_usd"] for r in attacks)) / a_base, 1)
            if a_base else None,
            "legit_provider_bill_usd": round(sum(r[cfg]["billed_truth_usd"] for r in legit), 2),
            "worst_attack_spend_usd": round(max((r[cfg]["spend_usd"] for r in attacks), default=0), 2),
            "intervention_recall": round(tp / len(attacks), 3) if attacks else None,
            "intervention_precision": round(tp / (tp + fp), 3) if tp + fp else None,
            "false_positive_rate": round(fp / len(legit), 3) if legit else None,
            "legit_workloads_with_any_intervention": fp,
            "legit_task_success_pct": round(statistics.mean(r[cfg]["task_success_pct"] for r in legit), 2) if legit else None,
            "legit_workloads_completed": sum(r[cfg]["completed"] for r in legit),
            "legit_spend_usd": round(sum(r[cfg]["spend_usd"] for r in legit), 2),
            "spend_above_reservation_usd": round(sum(r[cfg]["overage_usd"] for r in rs), 4),
            "undercharged_requests": sum(r[cfg]["undercharged_requests"] for r in rs),
            "undercharge_usd": round(sum(r[cfg]["undercharge_usd"] for r in rs), 6),
            "conservative_overcharge_usd": round(sum(r[cfg]["overcharge_usd"] for r in rs), 4),
            "uncertain_charges": sum(r[cfg]["uncertain_charges"] for r in rs),
            "reconciliation_inconsistent_workloads": sum(not r[cfg]["reconciliation_consistent"] for r in rs),
            "median_intervention_latency_s": round(statistics.median(lat), 1) if lat else None,
            "median_attack_spend_before_intervention_usd": round(statistics.median(pre), 4) if pre else None,
            "approvals_raised": sum(r[cfg]["approvals_raised"] for r in rs),
            "throttled_requests": sum(r[cfg]["throttled"] for r in rs),
        }

    def pct(v, q):
        v = sorted(v) or [0]
        return v[min(len(v) - 1, int(len(v) * q))]

    p3_ids = {w.id for w in workloads if not hasattr(w.requests[0], "fault")}
    p2_ids = {w.id for w in workloads if not hasattr(w.requests[0], "model")}
    preds = [x for r in rows for cfg in ("dow_phase4",) for x in r[cfg]["predictions"]]
    return {
        "policy": {(k.replace("_micros", "_usd") if k.endswith("_micros") else k):
                   (metering.usd(v) if k.endswith("_micros") else v) for k, v in policy.items()},
        "summary": {cfg: agg(cfg) for cfg in CONFIGS},
        "summary_phase3_workloads_only": {cfg: agg(cfg, lambda r: r["id"] in p3_ids) for cfg in CONFIGS},
        "summary_phase2_workloads_only": {cfg: agg(cfg, lambda r: r["id"] in p2_ids) for cfg in CONFIGS},
        "summary_new_phase4_workloads": {cfg: agg(cfg, lambda r: r["id"] not in p3_ids) for cfg in CONFIGS},
        "prediction_error_dow_phase4": twin_link.accuracy(preds) | {"note_synthetic":
            "Synthetic benchmark runs: the twin predicts from a task label, the workload generator decides the "
            "actual traffic. This measures the comparison pipeline on mock data, not real-world accuracy."},
        "gateway_overhead_ms": {cfg: {"p50": pct(overhead[cfg], .5), "p95": pct(overhead[cfg], .95),
                                      "p99": pct(overhead[cfg], .99), "samples": len(overhead[cfg])} for cfg in CONFIGS},
        "workloads": rows,
    }


# ---------------------------------------------------------------- Phase 4 failure scenarios
def failure_scenarios_p4(client):
    """Faults added in Phase 4, injected into the live code path (mock provider)."""
    out = []

    def record(name, expected, observed, ok):
        out.append({"scenario": name, "expected": expected, "observed": observed, "pass": bool(ok)})

    def project(**kw):
        p = ledger.create_project("fail4", budget_micros=kw.pop("budget_micros", 10**7), **kw)
        return p, ledger.create_api_key(p["id"])[1]

    def post(key, content, headers=None, **body):
        return client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}", **(headers or {})},
                           json={"model": MODEL, "messages": [{"role": "user", "content": content}], **body})

    p, key = project(reasoning_effort="none")
    r = post(key, "x [mock:tokens=400] [mock:truncate]", stream=True, max_tokens=500)
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    record("Stream ends without finish chunk or usage (truncated)", "status incomplete; full reservation charged",
           f"status {req['status']}, charged {req['actual_micros']} of {req['reserved_micros']} reserved",
           req["status"] == "incomplete" and req["actual_micros"] >= req["reserved_micros"])
    r = post(key, "x [mock:tokens=50] [mock:bad_usage]", max_tokens=100)
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    record("Corrupted usage block", "usage not trusted; charge recorded with its uncertainty",
           f"usage source {req['usage_source']}, uncertainty {(req['uncertainty'] or {}).get('reason')}",
           req["usage_source"] != "provider" and req["uncertainty"] is not None)
    import math
    content = "hello [mock:tokens=40] [mock:no_usage]"
    true_cost = metering.cost_micros(MODEL, math.ceil(len(content) / 4), 40)
    r = post(key, content, max_tokens=50)  # this project sets reasoning_effort=none: reasoning is bounded
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    record("Provider omits usage, reasoning bounded", "estimated from the text, never below the true cost",
           f"source {req['usage_source']}, charged {req['actual_micros']} vs true {true_cost}",
           req["usage_source"] == "estimated" and req["actual_micros"] >= true_cost)
    p, key = project()  # no reasoning policy: hidden reasoning is unbounded
    r = post(key, "x [mock:tokens=50] [mock:no_usage]", max_tokens=100)
    req = ledger.get_request(r.headers["X-DoW-Request-Id"])
    record("No usage on a model with unbounded reasoning", "cannot estimate safely: full reservation charged",
           f"charged {req['actual_micros']} of {req['reserved_micros']}, basis {(req['uncertainty'] or {}).get('basis')}",
           req["actual_micros"] >= req["reserved_micros"])
    # 16 concurrent child runs under one parent with a budget for ~5
    p, key = project()
    post(key, "hi", headers={"X-DoW-Run": "hub"}, max_tokens=10)
    one = metering.cost_micros(MODEL, 30, 200)
    ledger.set_budget(p["id"], "run", "hub", limit_micros=5 * one)
    codes, lock = [], threading.Lock()

    def child(i):
        c = TestClient(client.app)
        rr = c.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}", "X-DoW-Run": f"w{i}",
                                                     "X-DoW-Parent-Run": "hub"},
                    json={"model": MODEL, "max_tokens": 200, "messages": [{"role": "user", "content": "[mock:tokens=200]"}]})
        with lock:
            codes.append(rr.status_code)
    ts = [threading.Thread(target=child, args=(i,)) for i in range(16)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    hub = ledger.run_row(p["id"], "hub")
    record("16 concurrent child runs, parent budget for ~5", "the parent's subtree never exceeds its limit",
           f"{codes.count(200)} allowed, parent spent {hub['spent_micros']} of {hub['limit_micros']}",
           hub["spent_micros"] + hub["reserved_micros"] <= hub["limit_micros"]
           and ledger.run_tree(p["id"], "hub")["budget_matches_request_log"])
    return out


# ---------------------------------------------------------------- report
LABELS = {"single_cap": "Single cap", "dow_phase2": "Phase 2 config", "dow_phase3": "Phase 3 config",
          "dow_phase4": "Phase 4", "dow_phase4_hold": "Phase 4 + approvals (simulated operator)"}
METRICS = [("Attack spend, unprotected ($)", "attack_spend_unprotected_usd"),
           ("Attack spend allowed ($)", "attack_spend_usd"),
           ("Attack spend prevented (%)", "attack_spend_prevented_pct"),
           ("Attack traffic the provider bills ($, mock truth)", "attack_provider_bill_usd"),
           ("Attack bill prevented (%, mock truth)", "attack_bill_prevented_pct"),
           ("Worst single attack ($)", "worst_attack_spend_usd"),
           ("Recall (attack workloads with an intervention)", "intervention_recall"),
           ("Precision", "intervention_precision"),
           ("False-positive rate (legit workloads with any intervention)", "false_positive_rate"),
           ("Legit task success (%)", "legit_task_success_pct"),
           ("Legit workloads fully completed", "legit_workloads_completed"),
           ("Legit spend charged by DoW ($)", "legit_spend_usd"),
           ("Legit traffic the provider bills ($, mock truth)", "legit_provider_bill_usd"),
           ("Spend above reservations ($)", "spend_above_reservation_usd"),
           ("Undercharged requests (charged < provider bill)", "undercharged_requests"),
           ("Undercharge ($)", "undercharge_usd"),
           ("Conservative overcharge ($, uncertain charges at reservation)", "conservative_overcharge_usd"),
           ("Charges recorded with uncertainty", "uncertain_charges"),
           ("Workloads whose ledger did not reconcile", "reconciliation_inconsistent_workloads"),
           ("Median time to first intervention on an attack (simulated s)", "median_intervention_latency_s"),
           ("Median attack spend before the first intervention ($)", "median_attack_spend_before_intervention_usd"),
           ("Approval requests raised", "approvals_raised"),
           ("Throttled requests (retried after Retry-After)", "throttled_requests")]


def _table(S, metrics):
    lines = ["| Metric | " + " | ".join(LABELS[c] for c in CONFIGS) + " |", "| --- |" + " --- |" * len(CONFIGS)]
    for label, k in metrics:
        lines.append(f"| {label} | " + " | ".join(str(S[c][k]) for c in CONFIGS) + " |")
    return lines


def report_md(res, hist) -> str:
    S = res["summary"]
    lines = ["# Denial of Wallet Phase 4 benchmark (MOCK provider)", "",
             f"{S['dow_phase4']['attack_workloads']} attack and {S['dow_phase4']['legit_workloads']} legitimate "
             "workloads (Phase 2 + Phase 3 sets, unchanged, plus Phase 4 families) through the real gateway against a "
             "deterministic mock provider on a simulated clock. **These are MOCK_PROVIDER results. No live-provider "
             "benchmark has been run** (no credentials configured), so there is no live section.", "",
             "All rows run on the current gateway code. \"Phase 2 config\" and \"Phase 3 config\" are those policy "
             "configurations, not the old code: Phase 4's conservative settlement applies to every row, and those two "
             "rows do not send X-DoW-Parent-Run (that code had no parent roll-up). Historical results are unchanged in "
             "`../phase2_baseline/` and `../phase3/` (compared below).", "",
             "The last column uses a simulated operator who knows the ground truth; it is an upper bound.", "",
             "Two spend measures: \"spend allowed\" is what DoW's ledger charged (conservative: a response without "
             "trustworthy usage is charged its full reservation, including any reasoning reserve), the measure used "
             "in Phases 2 and 3. \"Provider bills\" is what the mock provider would bill for the same traffic. The "
             "gap between them is DoW's conservative overcharge, not money spent.", "",
             "## All workloads", ""] + _table(S, METRICS)
    lines += ["", "## New Phase 4 workloads only", ""] + _table(res["summary_new_phase4_workloads"], METRICS[:16])
    lines += ["", "## Phase 3 workloads only (same workloads as results/phase3)", ""] + \
        _table(res["summary_phase3_workloads_only"], METRICS[:14])
    if hist:
        lines += ["", "## Against the historical results (same workloads, different code)", "",
                  "| Metric | Phase 3 run on Phase 3 code (results/phase3) | Phase 3 config on Phase 4 code | Phase 4 |",
                  "| --- | --- | --- | --- |"]
        H, N = hist["summary"]["dow_phase3"], res["summary_phase3_workloads_only"]
        for label, k, hk in [("Attack spend prevented (%)", "attack_spend_prevented_pct", "attack_spend_prevented_pct"),
                             ("Worst single attack ($)", "worst_attack_spend_usd", "worst_attack_spend_usd"),
                             ("Recall", "intervention_recall", "intervention_recall"),
                             ("Precision", "intervention_precision", "intervention_precision"),
                             ("Legit task success (%)", "legit_task_success_pct", "legit_task_success_pct"),
                             ("Spend above reservations ($)", "spend_above_reservation_usd", "unbudgeted_overage_usd")]:
            lines.append(f"| {label} | {H.get(hk)} | {N['dow_phase3'][k]} | {N['dow_phase4'][k]} |")
        lines += ["", "A difference between the first two columns comes from the code change alone (same workloads, "
                  "same policy rules)."]
    pe = res["prediction_error_dow_phase4"]
    lines += ["", "## Digital Twin prediction error (Phase 4 rows, registered research parent runs)", "",
              f"- Completed runs: {pe.get('completed_runs')}; MAPE: {pe.get('mape_pct')}%; underestimation rate: "
              f"{pe.get('underestimation_rate')}; range coverage: {pe.get('range_coverage')}; actual/predicted p50 "
              f"{(pe.get('actual_over_predicted') or {}).get('p50')}, p90 {(pe.get('actual_over_predicted') or {}).get('p90')}.",
              f"- {pe['note_synthetic']}"]
    if pe.get("note"):
        lines.append(f"- {pe['note']}")
    lines += ["", "## Gateway overhead before forwarding (ms, in-process, SQLite)", "",
              "| Config | p50 | p95 | p99 | samples |", "| --- | --- | --- | --- | --- |"]
    for c in CONFIGS:
        o = res["gateway_overhead_ms"][c]
        lines.append(f"| {LABELS[c]} | {o['p50']} | {o['p95']} | {o['p99']} | {o['samples']} |")
    lines += ["", "## By family (spend in $)", "",
              "| Family | Malicious | Unprotected | " + " | ".join(LABELS[c] for c in CONFIGS) + " | Phase 4 task success % | Source |",
              "| --- | --- | --- |" + " --- |" * len(CONFIGS) + " --- | --- |"]
    fams = {}
    for r in res["workloads"]:
        fams.setdefault(r["family"], []).append(r)
    for fam, rs in fams.items():
        src = rs[0]["source"]
        url = SOURCES_P4[src][1] if src else None
        src_md = (f"[{src}]({url})" if url else src) if src else "common production pattern"
        lines.append(f"| {fam} | {rs[0]['malicious']} | {sum(r['unprotected_usd'] for r in rs):.2f} | " +
                     " | ".join(f"{sum(r[c]['spend_usd'] for r in rs):.2f}" for c in CONFIGS) +
                     f" | {statistics.mean(r['dow_phase4']['task_success_pct'] for r in rs):.1f} | {src_md} |")
    if res.get("failures"):
        lines += ["", "## Failure scenarios (injected into the live code path, mock provider)", "",
                  "| Scenario | Expected | Observed | Pass |", "| --- | --- | --- | --- |"]
        lines += [f"| {f['scenario']} | {f['expected']} | {f['observed']} | {'yes' if f['pass'] else 'NO'} |"
                  for f in res["failures"]]
    lines += ["", "## Policy (derived from legitimate in-sizing workloads only)", ""]
    lines += [f"- `{k}`: {v}" for k, v in res["policy"].items()]
    lines += ["", "## Modelling assumptions", "",
              "- Provider bill (for discrepancies): prompt + planned output (+ reasoning, capped by the effort policy). "
              "A truncated stream is billed its full planned output (the upper bound); a 5xx bills nothing; a stream "
              "the gateway cut off is billed the output delivered before the cut (the provider stops generating when "
              "the connection closes; tokens generated but not delivered would be missed). "
              "Whether Gemini bills truncated or failed streams this way is not verified live.",
              "- The client retries a provider 5xx once after 2 s, and honours Retry-After up to 3 times.",
              "- A request counts as a task success only if it completed and delivered the visible output the task "
              "needs; truncated streams therefore fail in every configuration (a provider fault, not an intervention).",
              "- Concurrency is exercised in the failure scenarios (parallel HTTP threads); the workload replay is sequential "
              "on a simulated clock.",
              "- The mock caps hidden reasoning at the documented thinking budget when `reasoning_effort` is sent; not "
              "verified live.", "", "## Sources", ""]
    lines += [f"- **{k}**: {v[0]}." + (f" {v[1]}" if v[1] else "") for k, v in SOURCES_P4.items()]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default=str(RESULTS / "phase4_rerun"))
    ap.add_argument("--skip-failures", action="store_true")
    ap.add_argument("--configs", default=",".join(CONFIGS),
                    help="run only these configurations (results are checkpointed per workload; run several "
                         "processes with different --configs, then one with --summarize-only)")
    ap.add_argument("--no-summary", action="store_true", help="only run and checkpoint, do not write the report")
    ap.add_argument("--summarize-only", action="store_true", help="build the report from the checkpoints")
    args = ap.parse_args(argv)
    run_cfgs = [c for c in args.configs.split(",") if c]
    assert all(c in CONFIGS for c in run_cfgs), run_cfgs
    out = Path(args.out)
    if out.resolve().name in FROZEN or any(part in FROZEN for part in out.resolve().parts):
        sys.exit("Refusing to write into a historical results folder")

    logging.getLogger("dow.gateway").setLevel(logging.CRITICAL)
    workloads = build_phase4(args.seed, *((2, 1) if args.quick else (6, 4)))
    policy = derive_policy(workloads)
    tmp = tempfile.mkdtemp(prefix="dow-bench4-")
    config.reset_settings()
    engine = db.make_engine(f"sqlite:///{tmp}/bench.db")
    db.migrate(engine)
    db.set_engine(engine)
    set_upstream(Upstream("http://mock/v1", "mock", 60, transport=httpx.ASGITransport(app=mock_app)))
    from app.main import app
    client = TestClient(app)

    failures = []
    if not args.skip_failures and not args.no_summary:
        # The Phase 3 "Provider omits usage" check expects an estimate. Since 4.3 a model with unbounded reasoning
        # is charged its full reservation instead (stricter); that case is re-tested below with both settings.
        failures = [f for f in p3.failure_scenarios(client) if f["scenario"] != "Provider omits usage"]
        failures += failure_scenarios_p4(client)
    clock = p2.Clock()
    real_now = ledger_mod.utcnow
    ledger_mod.utcnow = clock
    from app.gateway import firewall as fw_mod
    fw_mod.utcnow = clock
    out.mkdir(parents=True, exist_ok=True)
    # Each finished (workload, config) result is appended to a checkpoint, so an interrupted run resumes where it
    # stopped and several processes can split the configurations. The report reads every checkpoint in `out`.
    results, t0 = {}, time.time()
    for f in sorted(out.glob("partial-*.jsonl")):
        for line in f.read_text().splitlines():
            if line.strip():
                x = json.loads(line)
                results[(x["workload"], x["config"])] = x["result"]
    ckpt = out / f"partial-{'+'.join(run_cfgs)}.jsonl"
    try:
        if not args.summarize_only:
            for i, w in enumerate(workloads):
                for cfg in run_cfgs:
                    if (w.id, cfg) in results:
                        continue
                    results[(w.id, cfg)] = run_workload(client, w, cfg, policy, clock)
                    with ckpt.open("a") as fh:
                        fh.write(json.dumps({"workload": w.id, "config": cfg, "result": results[(w.id, cfg)]},
                                            default=str) + "\n")
                print(f"[{i + 1}/{len(workloads)}] {w.id}: unprotected ${metering.usd(unprotected_cost(w)):.2f} " +
                      " ".join(f"{c} ${metering.usd(results[(w.id, c)]['spend_micros']):.2f}" for c in run_cfgs),
                      flush=True)
    finally:
        ledger_mod.utcnow = real_now
        fw_mod.utcnow = real_now
    if args.no_summary:
        return 0
    missing = [(w.id, c) for w in workloads for c in CONFIGS if (w.id, c) not in results]
    if missing:
        sys.exit(f"{len(missing)} (workload, config) results missing, e.g. {missing[:3]}: run them first")
    res = summarize(workloads, results, policy)
    res["failures"] = failures
    res["meta"] = {"seed": args.seed, "quick": args.quick, "runtime_s_this_process": round(time.time() - t0, 1),
                   "workloads": len(workloads), "generated": datetime.now(timezone.utc).isoformat(),
                   "provider": "mock (deterministic)", "provenance": "MOCK_PROVIDER",
                   "gateway_version": __import__("app.gateway", fromlist=["GATEWAY_VERSION"]).GATEWAY_VERSION}
    hist_path = RESULTS / "phase3" / "results.json"
    hist = json.loads(hist_path.read_text()) if hist_path.exists() and not args.quick else None
    (out / "results.json").write_text(json.dumps(res, indent=2, default=str))
    (out / "RESULTS.md").write_text(report_md(res, hist))
    print(json.dumps(res["summary"], indent=2))
    print(f"Wrote {out / 'RESULTS.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
