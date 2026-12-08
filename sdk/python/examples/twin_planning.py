"""Digital Twin planning and execution. Before the run starts, the gateway's Digital Twin generates three plans
(cost / balanced / quality) with their assumptions and LLM cost range; the project's twin policy and the gateway's
own checks decide which plans are admissible (the hard-task hold below needs a configured twin_policy, e.g.
max_tokens 80000 and min_quality 80; without one the engine thresholds are advisory and the cheapest admissible plan
runs); with enforce=True the selected plan's upper bound x margin becomes the
run's budget. If NO plan is admissible the run is HELD (RunHeld) and nothing executes until an operator approves a
plan or rejects the run. Predictions are estimates, not accuracy claims: compare them with the measured spend."""
from _common import MODEL, client_from_env, mock, provenance
from dow_sdk import DoW, RunHeld


def main(dow: DoW, model: str = MODEL, wait_for_operator: bool = False, sleep=None) -> dict:
    out = {"provenance": provenance(dow)}
    task = {"description": "Summarise one support ticket thread", "context_length": 2000, "complexity_level": "simple"}
    with dow.run(task=task, enforce=True) as run_id:
        plan = dow.run_plan(run_id)
        out["plan"] = {k: plan[k] for k in ("plan_name", "model", "predicted_usd", "range_usd", "run_limit_usd",
                                            "run_request_limit", "selection")}
        for i in range(3):
            dow.chat(model=plan["model"], max_tokens=200,
                     messages=[{"role": "user", "content": f"Step {i} of the summary." + mock(dow, "[mock:tokens=150]")}])
    after = dow.run_plan(run_id)  # completed: actual cost measured by the gateway
    out["predicted_vs_actual"] = {"predicted_usd": after["predicted_usd"], "run_spend": dow.run_summary(run_id)["subtree_spent_usd"]}
    # A task no plan can satisfy under the project's twin policy: the gateway holds it instead of running it.
    hard = {"description": "Research and write a 2-page market brief", "context_length": 12000, "complexity_level": "complex"}
    try:
        dow.register_run(f"{run_id}-hard", hard, enforce=True)
        out["hard_task"] = "admissible under this project's policy"
    except RunHeld as exc:
        out["hard_task"] = {"held": True, "code": exc.code,
                            "rejected": [a["plan_name"] for a in exc.raw.get("dow", {}).get("rejected_alternatives", [])]}
        if wait_for_operator:
            kw = {"sleep": sleep} if sleep else {}
            out["hard_task"]["released_plan"] = dow.wait_for_plan(f"{run_id}-hard", **kw)["plan_name"]
    return out


if __name__ == "__main__":
    print(main(client_from_env()))
