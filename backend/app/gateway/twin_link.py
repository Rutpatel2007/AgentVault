"""Connects the Digital Twin (twin_engine engine) to real gateway runs, and measures how wrong it is.

1. Before a run starts, the client registers it (POST /v1/dow/runs) with a task description. The twin
   predicts the run's LLM cost (the same planner the dashboard uses). The prediction is stored.
2. If `enforce` is set, the run's gateway budget is derived from the prediction: money limit =
   the plan's upper LLM cost (every budgeted retry fires) x margin, request cap = (expected calls +
   retries) x margin. A run that goes far beyond its plan is then stopped by the ordinary run budget.
3. When the run ends (POST /v1/dow/runs/{id}/complete) the gateway records what the run actually cost,
   measured by the gateway itself. prediction_accuracy() reports the error over completed runs.

Only LLM spend that passes through the gateway is compared: the twin's tool costs (search, TTS) are
not observed by the gateway and are excluded from both sides. Nothing here claims an accuracy figure;
the numbers are computed from whatever runs exist, and the report says when there are too few."""
import math
import statistics
from typing import Any, Dict, List, Optional

import app.core.engine_path  # noqa: F401
from domain.models import Task
from engine.digital_twin import DigitalTwinFacade

from app.gateway import metering

MIN_RUNS_FOR_CONCLUSIONS = 20
DEFAULT_MARGIN = 1.5


def _plan_entry(plan) -> Dict[str, Any]:
    """One plan as stored before execution: its assumptions, its LLM cost envelope and the twin's policy verdict."""
    llm = float(plan.usage_breakdown.get("llm_cost", plan.estimated_cost))
    calls = max(1, int(plan.expected_llm_calls))
    upper = llm + plan.expected_retries * (llm / calls)
    return {"plan_name": plan.plan_name, "model": plan.selected_model,
            "assumptions": {"llm_calls": calls, "input_tokens": int(plan.expected_input_tokens),
                            "output_tokens": int(plan.expected_output_tokens), "retries": int(plan.expected_retries),
                            "steps": int(plan.expected_steps), "tool_calls": int(plan.expected_tool_calls)},
            "predicted_micros": metering.micros(llm), "lower_micros": metering.micros(llm),
            "upper_micros": int(math.ceil(upper * 1e6)),
            "uncertainty": "lower = no retry fires; upper = every budgeted retry re-issues an average call",
            "quality_score": float(plan.estimated_quality_score), "risk_score": float(plan.estimated_risk_score),
            "twin_policy": {"admissible": bool(plan.is_policy_admissible), "rejections": list(plan.rejection_reasons)}}


TWIN_POLICY_FIELDS = ("max_cost", "max_steps", "max_tool_calls", "max_retries", "max_tokens", "allowed_models",
                      "min_quality", "max_risk")


def twin_policy_of(project: Dict[str, Any]):
    """The project's Digital Twin policy (operator-configured `twin_policy`, else the engine defaults).
    Clients cannot loosen it: it is read from the project only."""
    from domain.models import EnterprisePolicy
    raw = project.get("twin_policy") or {}
    return EnterprisePolicy(**{k: v for k, v in raw.items() if k in TWIN_POLICY_FIELDS})


def validate_twin_policy(raw: Any) -> None:
    if raw is None:
        return
    if not isinstance(raw, dict) or set(raw) - set(TWIN_POLICY_FIELDS):
        raise ValueError(f"twin_policy may only contain {', '.join(TWIN_POLICY_FIELDS)}")
    twin_policy_of({"twin_policy": raw})  # raises ValueError (pydantic) on bad values


def predict(task: Dict[str, Any], plan_name: Optional[str] = None, project: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The twin's three plans for the task, each with its assumptions, cost envelope and the twin's policy
    verdict. Nothing is selected here: select_plan() decides after the gateway's own policy check, and
    fails closed when no plan is admissible."""
    t = Task(**{k: v for k, v in task.items() if k in ("description", "context_length", "complexity_level")})
    sim = DigitalTwinFacade.simulate_task(t, twin_policy_of(project or {}))
    if plan_name and not any(p.plan_name.lower() == plan_name.lower() for p in sim.plans):
        raise ValueError(f"Unknown plan '{plan_name}'. Plans: {', '.join(p.plan_name for p in sim.plans)}")
    enforced = bool((project or {}).get("twin_policy"))
    plans = [_plan_entry(p) for p in sim.plans]
    for p in plans:
        # Without an operator-configured twin_policy, the engine's built-in thresholds (a prototype default, not a
        # policy anyone chose) are advisory: they are recorded but do not reject plans. The gateway's own hard
        # checks always apply.
        p["twin_policy"]["enforced"] = enforced
    return {"plans": plans, "twin_policy_enforced": enforced,
            "recommended": sim.recommended_plan.plan_name if sim.recommended_plan else None,
            "requested": next((p.plan_name for p in sim.plans if plan_name and p.plan_name.lower() == plan_name.lower()), None),
            "explanation": sim.selection_explanation}


def _twin_ok(p: Dict[str, Any]) -> bool:
    tp = p["twin_policy"]
    return bool(tp["admissible"]) or not tp.get("enforced", True)


def _admissible(p: Dict[str, Any]) -> bool:
    return _twin_ok(p) and bool((p.get("gateway_policy") or {}).get("fits", True))


def _rejections(p: Dict[str, Any]) -> List[str]:
    twin = p["twin_policy"]["rejections"] if p["twin_policy"].get("enforced", True) else []
    return [f"twin policy: {r}" for r in twin] + \
        [f"gateway policy: {r}" for r in (p.get("gateway_policy") or {}).get("problems", [])]


def select_plan(pred: Dict[str, Any]) -> Dict[str, Any]:
    """Chooses the plan to execute, FAIL CLOSED (Stage B). A plan is admissible only if it passes the twin's
    policy AND the gateway's own check (priced, allowed model, enforced budget fits the project's remaining
    money). Order: the client's requested plan (never overridden: if it is rejected the run is held), else the
    twin's recommendation, else another admissible plan. If none is admissible the run is HELD for an operator:
    nothing is executed, and the rejected alternatives with their reasons are stored."""
    plans = pred["plans"]
    by_name = {p["plan_name"]: p for p in plans}
    chosen, basis = None, None
    if pred.get("requested"):
        p = by_name[pred["requested"]]
        if _admissible(p):
            chosen, basis = p, "requested_by_client"
        else:
            basis = "requested_plan_rejected"
    else:
        rec = by_name.get(pred.get("recommended") or "")
        if rec and _admissible(rec):
            chosen, basis = rec, "twin_recommended"
        else:
            alts = [p for p in plans if _admissible(p)]
            if alts and pred.get("twin_policy_enforced", True):
                chosen = max(alts, key=lambda p: (p["quality_score"], -p["upper_micros"]))
                basis = "admissible_alternative"
            elif alts:  # no twin policy: the cheapest plan the gateway accepts (smallest enforced budget)
                chosen = min(alts, key=lambda p: (p["upper_micros"], -p["quality_score"]))
                basis = "cheapest_admissible_no_twin_policy"
            else:
                basis = "no_admissible_plan"
    for p in plans:
        p.pop("selected", None)
    rejected = [{"plan_name": p["plan_name"], "reasons": _rejections(p)} for p in plans if not _admissible(p)]
    selection = {"basis": basis, "explanation": pred.get("explanation"), "admissible": chosen is not None,
                 "rejected_alternatives": rejected}
    if chosen is None:
        why = ("the requested plan '%s' is not admissible" % pred["requested"]) if pred.get("requested") \
            else "no plan satisfies both the Digital Twin policy and the gateway policy"
        selection["held_reason"] = f"Run held: {why}. An operator must approve a plan or reject the run."
        return {"held": True, "plan_name": None, "selection": selection, "plans": plans}
    chosen["selected"] = True
    return {"held": False, "plan_name": chosen["plan_name"], "model": chosen["model"],
            "predicted_micros": chosen["predicted_micros"], "lower_micros": chosen["lower_micros"],
            "upper_micros": chosen["upper_micros"], "expected_llm_calls": chosen["assumptions"]["llm_calls"],
            "expected_retries": chosen["assumptions"]["retries"], "plans": plans, "selection": selection}


def calibrate(plans: List[Dict[str, Any]], history: List[Dict[str, Any]], task: Dict[str, Any]) -> Dict[str, Any]:
    """Conservative budget selection from observed history. If at least MIN_RUNS_FOR_CONCLUSIONS completed runs of
    the same workload type (complexity level) exist and they cost more than predicted (p90 of actual/predicted
    > 1), every plan's upper bound is raised by that factor. It never lowers a bound. Returns what was done."""
    kind = workload_type(task)
    ratios = [r["actual_micros"] / r["predicted_micros"] for r in history
              if r.get("status") == "completed" and r.get("actual_micros") is not None and r.get("predicted_micros")
              and workload_type(r.get("task") or {}) == kind]
    info: Dict[str, Any] = {"workload_type": kind, "observed_runs": len(ratios), "applied": False,
                            "min_runs": MIN_RUNS_FOR_CONCLUSIONS}
    if len(ratios) < MIN_RUNS_FOR_CONCLUSIONS:
        info["note"] = "Too few completed runs of this workload type; the twin's own range is used unchanged."
        return info
    factor = _pct(ratios, 0.9) or 1.0
    info["p90_actual_over_predicted"] = round(factor, 3)
    if factor > 1.0:
        for p in plans:
            p["uncalibrated_upper_micros"] = p["upper_micros"]
            p["upper_micros"] = int(math.ceil(p["upper_micros"] * factor))
        info["applied"] = True
        info["note"] = ("Past runs of this type cost more than predicted: upper bounds raised by the observed p90 "
                        "ratio. Bounds are never lowered from history.")
    return info


def workload_type(task: Dict[str, Any]) -> str:
    return str(task.get("complexity_level") or "unspecified")


def gateway_policy_check(plans: List[Dict[str, Any]], project: Dict[str, Any], remaining_micros: Optional[int],
                         margin: float) -> None:
    """Adds the gateway's own verdict to each plan: is its model priced and allowed in this project, and does
    its enforced budget (upper x margin) fit what is left of the project budget. Deterministic; no LLM."""
    allowed = project.get("allowed_models")
    for p in plans:
        problems = []
        try:
            metering.model_prices(p["model"])
        except metering.UnpricedModel:
            problems.append(f"model '{p['model']}' has no gateway price: every request would be refused")
        if allowed and p["model"] not in allowed:
            problems.append(f"model '{p['model']}' is not in this project's allowed models")
        need = int(math.ceil(p["upper_micros"] * margin))
        if remaining_micros is not None and need > remaining_micros:
            problems.append(f"its run budget ${metering.usd(need):.6f} exceeds the project's remaining "
                            f"${metering.usd(remaining_micros):.6f}")
        p["gateway_policy"] = {"fits": not problems, "problems": problems,
                               "run_limit_micros": need,
                               "run_request_limit": int(math.ceil((p["assumptions"]["llm_calls"]
                                                                  + p["assumptions"]["retries"]) * margin))}


def run_limits(pred: Dict[str, Any], margin: float) -> Dict[str, int]:
    return {"limit_micros": int(math.ceil(pred["upper_micros"] * margin)),
            "request_limit": int(math.ceil((pred["expected_llm_calls"] + pred["expected_retries"]) * margin))}


def _pct(values: List[float], q: float) -> Optional[float]:
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def accuracy(rows: List[Dict[str, Any]], by_type: bool = False) -> Dict[str, Any]:
    """Prediction error over completed runs (predicted vs gateway-measured LLM spend)."""
    done = [r for r in rows if r.get("status") == "completed" and r.get("actual_micros") is not None]
    n = len(done)
    out: Dict[str, Any] = {"completed_runs": n, "sufficient_data": n >= MIN_RUNS_FOR_CONCLUSIONS,
                           "note": None if n >= MIN_RUNS_FOR_CONCLUSIONS else
                           f"Fewer than {MIN_RUNS_FOR_CONCLUSIONS} completed runs: treat these numbers as anecdotes, not accuracy."}
    if not n:
        if not by_type:
            out["by_workload_type"] = {}
        return out
    abs_err = [abs(r["actual_micros"] - r["predicted_micros"]) for r in done]
    nonzero = [r for r in done if r["actual_micros"] > 0]
    ape = [abs(r["actual_micros"] - r["predicted_micros"]) / r["actual_micros"] for r in nonzero]
    ratios = [r["actual_micros"] / r["predicted_micros"] for r in done if r["predicted_micros"] > 0]
    out.update({
        "mape_pct": round(100 * statistics.fmean(ape), 2) if ape else None,
        "runs_with_zero_spend": n - len(nonzero),
        "mean_abs_error_usd": metering.usd(int(statistics.fmean(abs_err))),
        "median_abs_error_usd": metering.usd(int(statistics.median(abs_err))),
        "underestimation_rate": round(sum(r["actual_micros"] > r["predicted_micros"] for r in done) / n, 4),
        "range_coverage": round(sum(r["lower_micros"] <= r["actual_micros"] <= r["upper_micros"] for r in done) / n, 4),
        "actual_over_predicted": {"p50": _round(_pct(ratios, 0.5)), "p90": _round(_pct(ratios, 0.9)),
                                  "max": _round(max(ratios) if ratios else None)},
        "suggested_margin_p90": _round(max(1.0, _pct(ratios, 0.9) or 1.0) if ratios else None),
    })
    if not by_type:
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for r in done:
            groups.setdefault(f"{workload_type(r.get('task') or {})} / {r.get('plan_name')}", []).append(r)
        out["by_workload_type"] = {k: accuracy(v, by_type=True) for k, v in sorted(groups.items())}
    return out


def _round(v: Optional[float]) -> Optional[float]:
    return None if v is None else round(v, 3)


# ---------------------------------------------------------------------------------------------- Phase 4.8
def _usd_fields(d: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(d)
    for k, v in d.items():
        if k.endswith("_micros") and isinstance(v, int):
            out[k[:-7] + "_usd"] = metering.usd(v)
    return out


def plans_view(plans: Optional[List[Dict[str, Any]]]) -> Optional[List[Dict[str, Any]]]:
    if plans is None:
        return None
    out = []
    for p in plans:
        v = _usd_fields(p)
        if p.get("gateway_policy"):
            v["gateway_policy"] = _usd_fields(p["gateway_policy"])
        out.append(v)
    return out


FAILED = ("upstream_error", "cut_off", "incomplete", "client_closed", "expired")


def observed(reqs: List[Dict[str, Any]]) -> Dict[str, Any]:
    """What the run actually did, from its request records only (DERIVED from the ledger)."""
    allowed = [r for r in reqs if r["decision"] == "ALLOW"]
    decisions: Dict[str, int] = {}
    actions: Dict[str, int] = {}
    retries = 0
    prev_failed = False
    for r in reqs:  # oldest first
        decisions[r["decision"]] = decisions.get(r["decision"], 0) + 1
        for reason in r.get("reasons") or []:
            if isinstance(reason, dict) and reason.get("action") and reason["action"] != "ALLOW":
                key = f"{reason['action']}:{reason.get('code')}"
                actions[key] = actions.get(key, 0) + 1
        failed = r["decision"] != "ALLOW" or r["status"] in FAILED
        retries += 1 if prev_failed else 0
        prev_failed = failed
    in_flight = [r for r in allowed if r["status"] == "in_flight"]
    spent = sum(int(r["actual_micros"] or 0) for r in allowed)
    return {
        "requests": len(reqs), "llm_calls": len(allowed),
        "refused": len(reqs) - len(allowed), "failed_calls": sum(r["status"] in FAILED for r in allowed),
        "in_flight": len(in_flight),
        "retries_observed": retries,
        "retries_note": "requests sent right after a failed or refused one in the same run; client-side retries "
                        "that never reached the gateway are not visible",
        "input_tokens": sum(int(r["input_tokens"] or 0) for r in allowed),
        "output_tokens": sum(int(r["output_tokens"] or 0) for r in allowed),
        "usage_sources": _count(r.get("usage_source") or "none" for r in allowed),
        "spent_micros": spent, "in_flight_reserved_micros": sum(int(r["reserved_micros"] or 0) for r in in_flight),
        "decisions": decisions, "interventions": actions,
        "models": _count(r["model"] for r in allowed),
        "first_request_at": reqs[0]["created_at"] if reqs else None,
        "last_request_at": reqs[-1]["created_at"] if reqs else None,
    }


def _count(it) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for x in it:
        out[x] = out.get(x, 0) + 1
    return out


def _err(actual: int, predicted: int, lower: int, upper: int) -> Dict[str, Any]:
    return _usd_fields({"signed_error_micros": actual - predicted, "abs_error_micros": abs(actual - predicted),
            "pct_error": round(100 * abs(actual - predicted) / actual, 2) if actual else None,
            "actual_over_predicted": round(actual / predicted, 3) if predicted else None,
            "underestimated": actual > predicted, "within_range": lower <= actual <= upper})


def run_comparison(ledger, project_id: str, run_id: str) -> Optional[Dict[str, Any]]:
    pred = ledger.get_run_prediction(project_id, run_id)
    if not pred:
        return None
    tree = ledger.run_tree(project_id, run_id)

    def ids(n):
        yield n["run_id"]
        for c in n["children"]:
            yield from ids(c)
    run_ids = list(ids(tree)) if tree else [run_id]
    return comparison(pred, tree, ledger.requests_for_runs(project_id, run_ids))


def comparison(pred: Dict[str, Any], tree: Optional[Dict[str, Any]], reqs: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Before / during / after for one registered run. Predictions come from the stored row (SIMULATED);
    every actual number comes from the request log or the run budget (DERIVED). Nothing is estimated here."""
    obs = observed(reqs)
    run_ids = sorted({r["run_id"] for r in reqs})
    stored_first = obs["first_request_at"] is None or pred["created_at"] <= obs["first_request_at"]
    sel = next((p for p in (pred.get("plans") or []) if p.get("selected")), None)
    before = {
        "provenance": "SIMULATED", "stored_at": pred["created_at"], "stored_before_first_request": stored_first,
        "task": pred["task"], "selected_plan": pred["plan_name"], "model": pred["model"],
        "predicted_micros": pred["predicted_micros"], "lower_micros": pred["lower_micros"],
        "upper_micros": pred["upper_micros"], "expected_llm_calls": pred["expected_llm_calls"],
        "assumptions": sel["assumptions"] if sel else None, "selection": pred.get("selection"),
        "plans": plans_view(pred.get("plans")),
        "enforced": pred["enforced"], "margin": pred.get("margin"),
        "run_limit_micros": pred["run_limit_micros"], "run_request_limit": pred["run_request_limit"],
    }
    during = {"provenance": "DERIVED", "runs_included": run_ids, **obs,
              "budget": tree["budget"] if tree else None,
              "budget_matches_request_log": tree["budget_matches_request_log"] if tree else None}
    if sel:
        a = sel["assumptions"]
        during["progress_vs_plan"] = {
            "llm_calls": [obs["llm_calls"], a["llm_calls"]], "input_tokens": [obs["input_tokens"], a["input_tokens"]],
            "output_tokens": [obs["output_tokens"], a["output_tokens"]], "retries": [obs["retries_observed"], a["retries"]],
            "spent_micros": [obs["spent_micros"], pred["upper_micros"]],
            "note": "[observed so far, plan] (spend is compared with the plan's upper bound)"}
    before, during = _usd_fields(before), _usd_fields(during)
    out = {"run_id": pred["run_id"], "status": pred["status"], "before": before, "during": during, "after": None}
    out.update(resolution=pred.get("resolution"), resolved_by=pred.get("resolved_by"),
               resolved_at=pred.get("resolved_at"))
    if pred["status"] != "completed" or pred["actual_micros"] is None:
        return out
    actual = int(pred["actual_micros"])
    after = {"provenance": "DERIVED", "completed_at": pred["completed_at"], "actual_micros": actual,
             "actual_requests": pred["actual_requests"],
             "request_log_micros": obs["spent_micros"] + obs["in_flight_reserved_micros"],
             "actual_source": "run budget counter at completion (own + child runs; in-flight requests at their "
                              "reservation), cross-checked against the request log",
             **_err(actual, pred["predicted_micros"], pred["lower_micros"], pred["upper_micros"])}
    if sel:
        a = sel["assumptions"]
        after["counts"] = {"llm_calls": {"predicted": a["llm_calls"], "actual": obs["llm_calls"]},
                           "input_tokens": {"predicted": a["input_tokens"], "actual": obs["input_tokens"]},
                           "output_tokens": {"predicted": a["output_tokens"], "actual": obs["output_tokens"]},
                           "retries": {"predicted": a["retries"], "actual_observed": obs["retries_observed"]}}
    alts = []
    for p in pred.get("plans") or []:
        alt = {"plan_name": p["plan_name"], "model": p["model"], "executed": bool(p.get("selected")),
               "predicted_micros": p["predicted_micros"], "lower_micros": p["lower_micros"],
               "upper_micros": p["upper_micros"], "provenance": "SIMULATED",
               "prediction_vs_this_run": _err(actual, p["predicted_micros"], p["lower_micros"], p["upper_micros"])}
        try:
            alt["same_tokens_at_this_model_micros"] = metering.cost_micros(p["model"], obs["input_tokens"],
                                                                           obs["output_tokens"])
        except metering.UnpricedModel:
            alt["same_tokens_at_this_model_micros"] = None
        alts.append(_usd_fields(alt))
    after["alternatives"] = alts
    after["alternatives_note"] = ("Only the selected plan ran. The other plans' real cost is unknown: their rows show "
                                  "their own predictions, and the run's measured tokens priced at their model "
                                  "(DERIVED counterfactual that ignores that they would make different calls).")
    out["after"] = _usd_fields(after)
    return out
