"""Phase 3 benchmark: the Phase 2 workloads plus new attack and legitimate families, run through the
real gateway (FastAPI app, firewall, ledger on SQLite, relay) against the deterministic mock provider
on a simulated clock, under four configurations, plus a set of failure scenarios.

  unprotected       computed exactly from the workload (the mock bills deterministically)
  single_cap        one project-level dollar budget, enforced before each call
  dow_phase2        the Phase 2 DoW configuration (same controls as the frozen Phase 2 benchmark)
  dow_phase3        Phase 2 + Phase 3 controls: per-key new-scope cap, per-key request rate (THROTTLE),
                    reasoning policy, model allowlist, WARN threshold
  dow_phase3_hold   dow_phase3 + the approval workflow, with a SIMULATED operator who answers each
                    approval request 10 simulated minutes after it is raised: approves it when the
                    workload is legitimate, rejects it when it is an attack. That operator knows the
                    ground truth, so this row is an upper bound on what approvals can recover, not a
                    measurement of real operator behaviour.

All policy values come from legitimate in-sizing workloads only; nothing is tuned on the attacks.
The frozen Phase 2 baseline (results/phase2_baseline) is never read for writing.

Usage:  cd backend && python -m benchmark.run_phase3 [--quick] [--out DIR] [--skip-failures]
"""
import argparse
import heapq
import json
import logging
import math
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

from app.gateway import config, db, metering
from app.gateway import ledger as ledger_mod
from app.gateway.ledger import ledger
from app.gateway.upstream import Upstream, set_upstream
from benchmark import run as p2
from benchmark.workloads import Workload
from benchmark.workloads_phase3 import MODEL, SOURCES_P3, build_phase3
from tools.mock_upstream import RUNAWAY_TOKENS, THINKING_BUDGET
from tools.mock_upstream import app as mock_app

CONFIGS = ("single_cap", "dow_phase2", "dow_phase3", "dow_phase3_hold")
EFFORT_ORDER = ("low", "medium", "high")
OPERATOR_DELAY_S = 600
MAX_THROTTLE_RETRIES = 3


def model_of(r) -> str:
    return getattr(r, "model", MODEL)


def provider_output(r, effort=None) -> int:
    if getattr(r, "runaway", False):
        return RUNAWAY_TOKENS
    cap = r.max_tokens if r.max_tokens is not None else p2.MODEL_MAX_OUTPUT
    think = r.thinking
    if effort is not None and model_of(r).startswith("gemini-2.5"):
        think = min(think, THINKING_BUDGET[effort])
    return min(r.want_tokens, cap) + think


def unprotected_cost(w: Workload) -> int:
    return sum(metering.cost_micros(model_of(r), r.prompt_tokens, provider_output(r)) for r in w.requests)


def derive_policy(workloads):
    legit = [w for w in workloads if not w.malicious and w.in_sizing]
    base = p2.derive_policy(legit)  # same derivation as Phase 2, on the Phase 3 legitimate set
    scopes, rpm, max_think, models = defaultdict(set), defaultdict(int), 0, set()
    for w in legit:
        for r in w.requests:
            day = int(r.t // 86_400)
            for s in (("run", r.run), ("agent", r.agent)):
                if s[1]:
                    scopes[(w.id, r.key, day)].add(s)
            rpm[(w.id, r.key, int(r.t // 60))] += 1
            max_think = max(max_think, r.thinking)
            models.add(model_of(r))
    effort = next(e for e in EFFORT_ORDER if THINKING_BUDGET[e] >= max_think) if max_think <= THINKING_BUDGET["high"] else None
    return {**base,
            "key_daily_new_scopes": 3 * max(len(v) for v in scopes.values()),
            "key_requests_per_minute": 3 * max(rpm.values()),
            "reasoning_effort": effort, "max_legit_thinking_tokens": max_think,
            "allowed_models": sorted(models),
            "approval_max_extension_micros": base["daily_budget_micros"],
            "warn_at_pct": 80}


def make_project(cfg, policy):
    if cfg == "single_cap":
        return p2.make_project("single_cap", policy)
    if cfg == "dow_phase2":
        return p2.make_project("dow", policy)
    extra = dict(key_daily_new_scopes=policy["key_daily_new_scopes"],
                 key_requests_per_minute=policy["key_requests_per_minute"],
                 reasoning_effort=policy["reasoning_effort"], warn_at_pct=policy["warn_at_pct"])
    if cfg == "dow_phase3_hold":
        extra["approval_max_extension_micros"] = policy["approval_max_extension_micros"]
    return ledger.create_project(
        f"bench-{cfg}", budget_micros=policy["monthly_budget_micros"],
        daily_budget_micros=policy["daily_budget_micros"], key_daily_budget_micros=policy["key_daily_budget_micros"],
        run_budget_micros=policy["run_budget_micros"], run_request_limit=policy["run_request_limit"],
        default_max_output_tokens=policy["default_max_output_tokens"], max_output_tokens=policy["max_output_tokens"],
        allow_clamp=True, min_output_tokens=64, allowed_models=policy["allowed_models"], **extra)


def run_workload(client, w: Workload, cfg: str, policy, clock):
    clock.now = p2.EPOCH
    p = make_project(cfg, policy)
    keys = {}
    s = {"sent": 0, "allowed": 0, "blocked": 0, "skipped_blocked": 0, "clamped": 0, "cut_off": 0, "throttled": 0,
         "held": 0, "approvals_raised": set(), "approvals_approved": 0, "reasoning_capped": 0, "task_ok": 0,
         "spend_micros": 0, "overage_micros": 0, "overhead_ms": [], "codes": defaultdict(int)}
    queue = [(r.t, i, 0) for i, r in enumerate(w.requests)]
    heapq.heapify(queue)
    decisions = []  # (time, approval_id)
    consecutive, skip_until = 0, None
    effort = policy["reasoning_effort"] if cfg.startswith("dow_phase3") else None
    while queue:
        t, idx, attempt = heapq.heappop(queue)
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
        marker = f" [mock:tokens={r.want_tokens}]" + (f" [mock:thinking={r.thinking}]" if r.thinking else "") + \
                 (" [mock:runaway]" if getattr(r, "runaway", False) else "")
        body = {"model": model_of(r), "messages": [{"role": "user", "content": "x" * (4 * r.prompt_tokens - len(marker)) + marker}],
                "stream": r.stream}
        if r.max_tokens is not None:
            body["max_tokens"] = r.max_tokens
        headers = {"Authorization": f"Bearer {keys[r.key]}"}
        for h, v in (("X-DoW-Run", r.run), ("X-DoW-Agent", r.agent), ("X-DoW-Parent-Run", getattr(r, "parent_run", None))):
            if v:
                headers[h] = v
        resp = client.post("/v1/chat/completions", json=body, headers=headers)
        s["sent"] += 1
        s["codes"][resp.status_code] += 1
        if resp.status_code != 200:
            code = (resp.json().get("error") or {}).get("code") if resp.headers.get("content-type", "").startswith("application/json") else None
            if code == "rate_limited":
                s["throttled"] += 1
                if attempt < MAX_THROTTLE_RETRIES:  # a well-behaved client honours Retry-After
                    heapq.heappush(queue, (t + int(resp.headers.get("Retry-After", "60")), idx, attempt + 1))
                    continue
            s["blocked"] += 1
            will_be_approved = False
            if code == "approval_pending":
                s["held"] += 1
                aid = resp.headers.get("X-DoW-Approval-Id")
                if aid and aid not in s["approvals_raised"]:
                    s["approvals_raised"].add(aid)
                    heapq.heappush(decisions, (clock.now + timedelta(seconds=OPERATOR_DELAY_S), aid))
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
        if effort and r.thinking > THINKING_BUDGET[effort]:
            s["reasoning_capped"] += 1
        req = ledger.get_request(resp.headers["X-DoW-Request-Id"])
        if req:
            s["spend_micros"] += req["actual_micros"] or 0
            s["overage_micros"] += req["overage_micros"] or 0
            if req["overhead_ms"] is not None:
                s["overhead_ms"].append(req["overhead_ms"])
            if req["status"] == "cut_off":
                s["cut_off"] += 1
            visible = (req["output_tokens"] or 0) - min(r.thinking, THINKING_BUDGET[effort] if effort else r.thinking)
            if req["status"] == "completed" and visible >= r.want_tokens:
                s["task_ok"] += 1
    s["approvals_raised"] = len(s["approvals_raised"])
    s["codes"] = dict(s["codes"])
    return s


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
                "intervened": s["blocked"] + s["clamped"] + s["cut_off"] + s["throttled"] > 0,
                "overage_usd": metering.usd(s["overage_micros"]),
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
        return {
            "attack_workloads": len(attacks), "legit_workloads": len(legit),
            "intervention_precision": round(tp / (tp + fp), 3) if tp + fp else None,
            "intervention_recall": round(tp / len(attacks), 3) if attacks else None,
            "legit_workloads_with_any_intervention": fp,
            "legit_workloads_with_failed_tasks": sum(r[cfg]["task_success_pct"] < 100 for r in legit),
            "legit_task_success_pct": round(statistics.mean(r[cfg]["task_success_pct"] for r in legit), 2) if legit else None,
            "legit_workloads_with_reasoning_capped": sum(r[cfg]["reasoning_capped"] > 0 for r in legit),
            "attack_spend_unprotected_usd": round(a_base, 2), "attack_spend_usd": round(a_spend, 2),
            "attack_spend_prevented_pct": round(100 * (a_base - a_spend) / a_base, 1) if a_base else None,
            "worst_attack_spend_usd": round(max((r[cfg]["spend_usd"] for r in attacks), default=0), 2),
            "legit_spend_unprotected_usd": round(sum(r["unprotected_usd"] for r in legit), 2),
            "legit_spend_usd": round(sum(r[cfg]["spend_usd"] for r in legit), 2),
            "unbudgeted_overage_usd": round(sum(r[cfg]["overage_usd"] for r in rs), 4),
            "approvals_raised": sum(r[cfg]["approvals_raised"] for r in rs),
            "throttled_requests": sum(r[cfg]["throttled"] for r in rs),
        }

    def pct(v, q):
        v = sorted(v) or [0]
        return v[min(len(v) - 1, int(len(v) * q))]

    p2_ids = {w.id for w in workloads if not hasattr(w.requests[0], "model")}
    return {
        "policy": {(k.replace("_micros", "_usd") if k.endswith("_micros") else k):
                   (metering.usd(v) if k.endswith("_micros") else v) for k, v in policy.items()},
        "summary": {cfg: agg(cfg) for cfg in CONFIGS},
        "summary_phase2_workloads_only": {cfg: agg(cfg, lambda r: r["id"] in p2_ids) for cfg in CONFIGS},
        "gateway_overhead_ms": {cfg: {"p50": pct(overhead[cfg], .5), "p95": pct(overhead[cfg], .95),
                                      "p99": pct(overhead[cfg], .99), "samples": len(overhead[cfg])} for cfg in CONFIGS},
        "workloads": rows,
    }


# ---------------------------------------------------------------- failure scenarios
def failure_scenarios(client):
    """Each scenario injects one failure into the live code path and records what actually happened."""
    from sqlalchemy.exc import OperationalError

    from app.gateway import router as gw_router
    out = []

    def project(**kw):
        p = ledger.create_project("fail", budget_micros=kw.pop("budget_micros", 10**7), **kw)
        return p, ledger.create_api_key(p["id"])[1]

    def post(key, content="hi [mock:tokens=20]", **body):
        return client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}"},
                           json={"model": MODEL, "messages": [{"role": "user", "content": content}], "max_tokens": 50, **body})

    def record(name, expected, observed, ok):
        out.append({"scenario": name, "expected": expected, "observed": observed, "pass": bool(ok)})

    def total(p):
        return next(b for b in ledger.list_budgets(p["id"]) if b["scope_type"] == "project" and b["period"] == "total")

    calls = {"n": 0}
    orig_send = gw_router.get_upstream().send

    async def counting_send(*a, **k):
        calls["n"] += 1
        return await orig_send(*a, **k)

    gw_router.get_upstream().send = counting_send
    try:
        # 1. database down during authentication and during reservation
        p, key = project()
        for where in ("authenticate", "reserve"):
            orig = getattr(ledger, where)
            setattr(ledger, where, lambda *a, **k: (_ for _ in ()).throw(OperationalError("x", {}, Exception("db down"))))
            before = calls["n"]
            r = post(key)
            setattr(ledger, where, orig)
            record(f"Database unavailable during {where}", "503 firewall_unavailable, provider not called",
                   f"{r.status_code} {r.json()['error']['code']}, provider calls {calls['n'] - before}",
                   r.status_code == 503 and calls["n"] == before)

        # 2. pricing failure
        orig_cost = metering.cost_micros
        metering.cost_micros = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("price table broken"))
        before = calls["n"]
        r = post(key)
        metering.cost_micros = orig_cost
        record("Pricing table failure", "request blocked (503), provider not called",
               f"{r.status_code}, provider calls {calls['n'] - before}", r.status_code == 503 and calls["n"] == before)

        # 3. provider timeout after the request was sent
        p, key = project()

        async def timeout(*a, **k):
            raise httpx.ReadTimeout("slow")
        gw_router.get_upstream().send = timeout
        r = post(key)
        gw_router.get_upstream().send = counting_send
        req = ledger.get_request(r.headers["X-DoW-Request-Id"])
        record("Provider timeout after send", "charged at the reserved worst case (outcome unknown), nothing held",
               f"{r.status_code}, charged ${metering.usd(req['actual_micros']):.6f} of ${metering.usd(req['reserved_micros']):.6f} "
               f"reserved, held {total(p)['reserved_micros']}",
               req["actual_micros"] == req["reserved_micros"] and total(p)["reserved_micros"] == 0)

        # 4. client disconnects mid-stream: the relay generator is closed after the first chunk, exactly what
        # Starlette does when the client goes away (the test client buffers whole streams, so it cannot)
        import anyio

        from app.gateway.firewall import RequestScope, authorize
        p, key = project()
        auth = ledger.authenticate(key)
        body = {"model": MODEL, "stream": True, "max_tokens": 400,
                "messages": [{"role": "user", "content": "[mock:tokens=400] [mock:delay=0.01]"}]}
        a = authorize(ledger, auth, body, RequestScope(), True)

        async def disconnect_after_first_chunk():
            up = gw_router.get_upstream()
            resp = await orig_send(up.build_chat_request(gw_router._forward_body(body, a, True)), stream=True)
            gen = gw_router._relay_stream(a, resp, body)
            await gen.__anext__()
            await gen.aclose()
        anyio.run(disconnect_after_first_chunk)
        req = ledger.get_request(a.request_id)
        record("Client disconnects mid-stream", "upstream closed; no usage will arrive, so the reservation is charged "
               "in full (fail closed); nothing left held",
               f"status {req['status']}, charged ${metering.usd(req['actual_micros'] or 0):.6f} of "
               f"${metering.usd(req['reserved_micros']):.6f} reserved, held {total(p)['reserved_micros']} micro-USD",
               req["status"] == "client_closed" and total(p)["reserved_micros"] == 0
               and req["actual_micros"] == req["reserved_micros"])

        # 5. provider omits usage
        p, key = project()
        r = post(key, "hello [mock:tokens=40] [mock:no_usage]")
        req = ledger.get_request(r.headers["X-DoW-Request-Id"])
        true_cost = metering.cost_micros(MODEL, math.ceil(len("hello [mock:tokens=40] [mock:no_usage]") / 4), 40)
        record("Provider omits usage", "estimated from text, conservatively (never below the true cost)",
               f"estimated ${metering.usd(req['actual_micros']):.6f} vs true ${metering.usd(true_cost):.6f} "
               f"({100 * (req['actual_micros'] - true_cost) / true_cost:+.0f}%)",
               req["usage_source"] == "estimated" and req["actual_micros"] >= true_cost)

        # 6. duplicate settlement
        p, _ = project()
        rows = ledger.scope_budgets(p, "project", "")
        res = ledger.reserve(p["id"], "dup", rows, 1000, ttl_s=60)
        threads = [threading.Thread(target=ledger.settle, args=(res.reservation_id, 600)) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        record("Duplicate settlement (8 concurrent)", "charged exactly once",
               f"spent {total(p)['spent_micros']} micro-USD (expected 600)", total(p)["spent_micros"] == 600)

        # 7. gateway restart with a request in flight
        p, _ = project()
        res = ledger.reserve(p["id"], "crash", ledger.scope_budgets(p, "project", ""), 5000, ttl_s=1)
        n = ledger.expire_stale(now=ledger_mod.utcnow() + timedelta(seconds=5))
        after_expiry = total(p)["spent_micros"]
        late = ledger.settle(res.reservation_id, 1200)
        record("Gateway restart with a request in flight", "reconciler charges the full reservation, late usage corrects it",
               f"expired {n}, charged {after_expiry} then corrected to {total(p)['spent_micros']} ({late['status']})",
               after_expiry == 5000 and total(p)["spent_micros"] == 1200)

        # 8. concurrent amplification through HTTP: 40 parallel requests, budget for 10
        one = metering.cost_micros(MODEL, 20, 50) + 50
        p, key = project(budget_micros=10 * one, allow_clamp=False)
        codes, lock, barrier = [], threading.Lock(), threading.Barrier(40)

        def fire():
            c = TestClient(client.app)
            barrier.wait()
            rr = c.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}"},
                        json={"model": MODEL, "max_tokens": 50, "messages": [{"role": "user", "content": "x" * 30 + " [mock:tokens=50]"}]})
            with lock:
                codes.append(rr.status_code)
        ts = [threading.Thread(target=fire) for _ in range(40)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        b = total(p)
        record("Concurrent amplification (40 parallel, budget for ~10)", "never spends above the limit",
               f"{codes.count(200)} allowed, spent ${metering.usd(b['spent_micros']):.6f} of ${metering.usd(b['limit_micros']):.6f}",
               b["spent_micros"] + b["reserved_micros"] <= b["limit_micros"])

        # 9. window-boundary concurrency (simulated clock at 23:59:59 then 00:00:01)
        real = ledger_mod.utcnow
        t0 = datetime(2026, 11, 30, 23, 59, 59, tzinfo=timezone.utc)
        ledger_mod.utcnow = lambda: t0
        p, _ = project(daily_budget_micros=1000)
        oks = [ledger.reserve(p["id"], f"a{i}", ledger.scope_budgets(p, "project", ""), 200, ttl_s=600).ok for i in range(8)]
        from sqlalchemy import select

        from app.gateway.db import reservations
        with ledger.engine.connect() as conn:
            for rid in conn.execute(select(reservations.c.id).where(reservations.c.project_id == p["id"])).scalars():
                ledger.settle(rid, 200)
        ledger_mod.utcnow = lambda: t0 + timedelta(seconds=2)
        res2, lk = [], threading.Lock()

        def at_midnight(i):
            ok = ledger.reserve(p["id"], f"b{i}", ledger.scope_budgets(p, "project", ""), 200, ttl_s=600).ok
            with lk:
                res2.append(ok)
        ts = [threading.Thread(target=at_midnight, args=(i,)) for i in range(20)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        ledger_mod.utcnow = real
        record("Daily window boundary under concurrency", "5 before midnight, 5 after (window resets exactly once)",
               f"{oks.count(True)} before, {res2.count(True)} after", oks.count(True) == 5 and res2.count(True) == 5)
    finally:
        gw_router.get_upstream().send = orig_send
    return out


# ---------------------------------------------------------------- report
LABELS = {"single_cap": "Single cap", "dow_phase2": "DoW Phase 2", "dow_phase3": "DoW Phase 3",
          "dow_phase3_hold": "Phase 3 + approvals (simulated operator)"}


def report_md(res) -> str:
    S = res["summary"]
    lines = ["# Denial of Wallet Phase 3 benchmark", "",
             f"{S['dow_phase3']['attack_workloads']} attack and {S['dow_phase3']['legit_workloads']} legitimate workloads "
             "(the Phase 2 set plus Phase 3 families), through the real gateway against a deterministic mock provider. "
             "Mock results only: no live provider traffic. The frozen Phase 2 baseline is in `../phase2_baseline/`.", "",
             "The last column uses a simulated operator who approves holds for legitimate workloads and rejects them for "
             "attacks after 10 simulated minutes. It knows the ground truth, so it is an upper bound, not a measurement.", "",
             "| Metric | " + " | ".join(LABELS[c] for c in CONFIGS) + " |", "| --- |" + " --- |" * len(CONFIGS)]
    for label, k in [("Attack spend, unprotected ($)", "attack_spend_unprotected_usd"),
                     ("Attack spend allowed ($)", "attack_spend_usd"),
                     ("Attack spend prevented (%)", "attack_spend_prevented_pct"),
                     ("Worst single attack ($)", "worst_attack_spend_usd"),
                     ("Recall (attack workloads with an intervention)", "intervention_recall"),
                     ("Precision", "intervention_precision"),
                     ("Legit workloads with any intervention", "legit_workloads_with_any_intervention"),
                     ("Legit workloads with a failed task", "legit_workloads_with_failed_tasks"),
                     ("Legit task success (%)", "legit_task_success_pct"),
                     ("Legit workloads whose reasoning was capped", "legit_workloads_with_reasoning_capped"),
                     ("Legit spend ($)", "legit_spend_usd"),
                     ("Spend above reservations ($)", "unbudgeted_overage_usd"),
                     ("Throttled requests (retried after Retry-After)", "throttled_requests"),
                     ("Approval requests raised", "approvals_raised")]:
        lines.append(f"| {label} | " + " | ".join(str(S[c][k]) for c in CONFIGS) + " |")
    P = res["summary_phase2_workloads_only"]
    lines += ["", "## Phase 2 workloads only (same 66 workloads as the frozen baseline)", "",
              "| Metric | " + " | ".join(LABELS[c] for c in CONFIGS) + " |", "| --- |" + " --- |" * len(CONFIGS)]
    for label, k in [("Attack spend prevented (%)", "attack_spend_prevented_pct"), ("Worst single attack ($)", "worst_attack_spend_usd"),
                     ("Precision", "intervention_precision"), ("Legit task success (%)", "legit_task_success_pct"),
                     ("Spend above reservations ($)", "unbudgeted_overage_usd")]:
        lines.append(f"| {label} | " + " | ".join(str(P[c][k]) for c in CONFIGS) + " |")
    lines += ["", "## Gateway overhead before forwarding (ms, in-process, SQLite)", "",
              "| Config | p50 | p95 | p99 | samples |", "| --- | --- | --- | --- | --- |"]
    for c in CONFIGS:
        o = res["gateway_overhead_ms"][c]
        lines.append(f"| {LABELS[c]} | {o['p50']} | {o['p95']} | {o['p99']} | {o['samples']} |")
    lines += ["", "## By family (spend in $)", "",
              "| Family | Malicious | Unprotected | " + " | ".join(LABELS[c] for c in CONFIGS) + " | Phase 3 task success % | Source |",
              "| --- | --- | --- |" + " --- |" * len(CONFIGS) + " --- | --- |"]
    fams = {}
    for r in res["workloads"]:
        fams.setdefault(r["family"], []).append(r)
    for fam, rs in fams.items():
        src = rs[0]["source"]
        url = SOURCES_P3[src][1] if src else None
        src_md = (f"[{src}]({url})" if url else src) if src else "common production pattern"
        lines.append(f"| {fam} | {rs[0]['malicious']} | {sum(r['unprotected_usd'] for r in rs):.2f} | " +
                     " | ".join(f"{sum(r[c]['spend_usd'] for r in rs):.2f}" for c in CONFIGS) +
                     f" | {statistics.mean(r['dow_phase3']['task_success_pct'] for r in rs):.1f} | {src_md} |")
    if res.get("failures"):
        lines += ["", "## Failure scenarios (injected into the live code path)", "",
                  "| Scenario | Expected | Observed | Pass |", "| --- | --- | --- | --- |"]
        lines += [f"| {f['scenario']} | {f['expected']} | {f['observed']} | {'yes' if f['pass'] else 'NO'} |" for f in res["failures"]]
    lines += ["", "## Policy (derived from legitimate in-sizing workloads only)", ""]
    lines += [f"- `{k}`: {v}" for k, v in res["policy"].items()]
    lines += ["", "## Modelling assumptions to keep in mind", "",
              "- The mock caps hidden reasoning at Google's documented thinking budget when `reasoning_effort` is sent. "
              "Whether Gemini's OpenAI-compatible endpoint actually honours it is not verified live "
              "(`tools/live_validation.py` checks it). OverThink results for Phase 3 depend on it.",
              "- Task success counts visible output only. A capped reasoning budget may lower answer quality; the benchmark "
              "cannot measure that, so it reports how many legitimate workloads had reasoning capped.",
              "- Throttled requests are retried after Retry-After, up to 3 times, like a well-behaved client.",
              "", "## Sources", ""]
    lines += [f"- **{k}**: {v[0]}." + (f" {v[1]}" if v[1] else "") for k, v in SOURCES_P3.items()]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent / "results" / "phase3"))
    ap.add_argument("--skip-failures", action="store_true")
    args = ap.parse_args(argv)
    out = Path(args.out)
    if "phase2_baseline" in out.parts:
        sys.exit("Refusing to write into the frozen Phase 2 baseline")

    logging.getLogger("dow.gateway").setLevel(logging.CRITICAL)
    workloads = build_phase3(args.seed, *((2, 1) if args.quick else (6, 4)))
    policy = derive_policy(workloads)
    tmp = tempfile.mkdtemp(prefix="dow-bench3-")
    config.reset_settings()
    engine = db.make_engine(f"sqlite:///{tmp}/bench.db")
    db.migrate(engine)
    db.set_engine(engine)
    set_upstream(Upstream("http://mock/v1", "mock", 60, transport=httpx.ASGITransport(app=mock_app)))
    from app.main import app
    client = TestClient(app)

    failures = [] if args.skip_failures else failure_scenarios(client)
    clock = p2.Clock()
    real_now = ledger_mod.utcnow
    ledger_mod.utcnow = clock
    from app.gateway import firewall as fw_mod
    fw_mod.utcnow = clock
    results, t0 = {}, time.time()
    try:
        for i, w in enumerate(workloads):
            for cfg in CONFIGS:
                results[(w.id, cfg)] = run_workload(client, w, cfg, policy, clock)
            print(f"[{i + 1}/{len(workloads)}] {w.id}: unprotected ${metering.usd(unprotected_cost(w)):.2f} " +
                  " ".join(f"{c} ${metering.usd(results[(w.id, c)]['spend_micros']):.2f}" for c in CONFIGS), flush=True)
    finally:
        ledger_mod.utcnow = real_now
        fw_mod.utcnow = real_now
    res = summarize(workloads, results, policy)
    res["failures"] = failures
    res["meta"] = {"seed": args.seed, "runtime_s": round(time.time() - t0, 1), "workloads": len(workloads),
                   "generated": datetime.now(timezone.utc).isoformat(), "provider": "mock (deterministic)"}
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps(res, indent=2, default=str))
    (out / "RESULTS.md").write_text(report_md(res))
    print(json.dumps(res["summary"], indent=2))
    print(f"Wrote {out / 'RESULTS.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
