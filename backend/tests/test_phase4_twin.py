"""Phase 4.8 tests: Digital Twin live comparison. Three plans stored before execution, gateway policy check,
live totals from the request log, and after completion errors computed against the ledger only."""
from sqlalchemy import update

from app.gateway import metering
from app.gateway.db import run_predictions
from app.gateway.ledger import ledger
from tests.test_gateway import ADMIN, chat, gw, make_project  # noqa: F401
from tests.test_phase4_lab import run as lab_run

H = {"Authorization": f"Bearer {ADMIN}"}
SIMPLE = {"description": "Summarise one ticket", "context_length": 2000, "complexity_level": "simple"}
MEDIUM = {"description": "Compare three proposals", "context_length": 6000, "complexity_level": "medium"}


def register(client, key, run_id, task, **kw):
    r = client.post("/v1/dow/runs", json={"run_id": run_id, "task": task, **kw}, headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 200, r.text
    return r.json()


def twin(client, p, run_id):
    r = client.get(f"/admin/projects/{p['id']}/twin/{run_id}", headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def test_three_plans_are_stored_before_execution(client, gw):
    p, key = make_project()
    reg = register(client, key, "r1", SIMPLE, enforce=True)
    assert [x["plan_name"] for x in reg["plans"]] == ["Cost Optimized Plan", "Balanced Plan", "Quality Optimized Plan"]
    assert sum(1 for x in reg["plans"] if x.get("selected")) == 1 and reg["selection"]["basis"] == "twin_recommended"
    for x in reg["plans"]:
        assert set(x["assumptions"]) >= {"llm_calls", "input_tokens", "output_tokens", "retries"}
        assert x["lower_usd"] <= x["predicted_usd"] <= x["upper_usd"] and "gateway_policy" in x and "twin_policy" in x
    chat(client, key, "[mock:tokens=50]", headers={"X-DoW-Run": "r1"}, max_tokens=100)
    c = twin(client, p, "r1")
    assert c["before"]["stored_before_first_request"] and c["before"]["provenance"] == "SIMULATED"
    sel = next(x for x in c["before"]["plans"] if x.get("selected"))
    assert sel["gateway_policy"]["run_limit_micros"] == c["before"]["run_limit_micros"]  # the enforced budget


def test_no_admissible_plan_is_held_not_executed(client, gw):
    # Stage B: the old behaviour (run the cheapest rejected plan, basis fallback_no_admissible_plan) is gone.
    _, key = make_project(twin_policy={"max_tokens": 80000, "min_quality": 80.0, "max_risk": 30.0, "max_steps": 20})
    for kw in ({}, {"plan_name": "Balanced Plan"}):
        r = client.post("/v1/dow/runs", json={"run_id": f"m-{len(kw)}", "task": MEDIUM, **kw},
                        headers={"Authorization": f"Bearer {key}"})
        assert r.status_code == 409 and r.json()["error"]["code"] == "no_admissible_plan"
    assert register(client, key, "s2", SIMPLE, plan_name="Balanced Plan")["selection"]["basis"] == "requested_by_client"


def test_gateway_policy_flags_disallowed_models_and_small_budgets(client, gw):
    _, key = make_project(budget_micros=metering.micros(0.2), allowed_models=["gemini-2.5-flash"])
    plans = {x["plan_name"]: x["gateway_policy"] for x in register(client, key, "g1", SIMPLE)["plans"]}
    assert plans["Balanced Plan"]["fits"]
    assert any("allowed models" in m for m in plans["Cost Optimized Plan"]["problems"])
    q = plans["Quality Optimized Plan"]["problems"]
    assert any("allowed models" in m for m in q) and any("remaining" in m for m in q)


def test_live_totals_and_errors_come_from_the_ledger(client, gw):
    p, key = make_project()
    register(client, key, "job", SIMPLE, enforce=True)
    for n in (100, 300, 200):
        assert chat(client, key, f"[mock:tokens={n}]", headers={"X-DoW-Run": "job"}, max_tokens=400).status_code == 200
    gw.fail_connect = True
    chat(client, key, headers={"X-DoW-Run": "job"})  # a failed call ...
    gw.fail_connect = False
    chat(client, key, "[mock:tokens=10]", headers={"X-DoW-Run": "job"}, max_tokens=50)  # ... and the call after it
    reqs = ledger.list_requests(p["id"], run_id="job")
    d = twin(client, p, "job")["during"]
    assert d["requests"] == len(reqs) and d["spent_micros"] == sum(r["actual_micros"] or 0 for r in reqs)
    assert d["output_tokens"] == sum(r["output_tokens"] or 0 for r in reqs) and d["retries_observed"] == 1
    assert d["budget_matches_request_log"] and twin(client, p, "job")["after"] is None
    client.post("/v1/dow/runs/job/complete", headers={"Authorization": f"Bearer {key}"})
    c = twin(client, p, "job")
    a, b = c["after"], c["before"]
    actual = sum(r["actual_micros"] or 0 for r in reqs)
    assert a["actual_micros"] == a["request_log_micros"] == actual
    assert a["signed_error_micros"] == actual - b["predicted_micros"] and a["abs_error_micros"] == abs(actual - b["predicted_micros"])
    assert a["pct_error"] == round(100 * abs(actual - b["predicted_micros"]) / actual, 2)
    assert a["underestimated"] == (actual > b["predicted_micros"])
    assert len(a["alternatives"]) == 3 and [x["executed"] for x in a["alternatives"]].count(True) == 1
    flash = next(x for x in a["alternatives"] if x["model"] == "gemini-2.5-flash")
    assert flash["same_tokens_at_this_model_micros"] == metering.cost_micros("gemini-2.5-flash", d["input_tokens"], d["output_tokens"])


def test_pre_4_8_rows_still_compare(client, gw):
    p, key = make_project()
    register(client, key, "old", SIMPLE)
    with ledger.engine.begin() as conn:
        conn.execute(update(run_predictions).values(plans=None, selection=None, margin=None))
    chat(client, key, headers={"X-DoW-Run": "old"})
    client.post("/v1/dow/runs/old/complete", headers={"Authorization": f"Bearer {key}"})
    c = twin(client, p, "old")
    assert c["before"]["plans"] is None and c["after"]["alternatives"] == [] and c["after"]["actual_micros"] > 0
    assert client.get(f"/admin/projects/{p['id']}/twin/nope", headers=H).status_code == 404


def test_twin_lab_scenario(client, gw):
    out = lab_run(client, "twin_live_comparison")
    assert out["status"] == "completed", out["error"]
    rows = {t["run_id"]: t for t in out["summary"]["twin"]}
    assert set(rows) == {"twin-simple", "twin-medium", "twin-complex"}
    assert all(t["stored_before_first_request"] for t in rows.values())
    assert rows["twin-medium"]["stopped_by"] and rows["twin-medium"]["underestimated"]  # ran past its plan, stopped
    assert rows["twin-complex"]["selection"] == "requested_by_client"
    held = out["summary"]["held_runs"]
    assert [h["run_id"] for h in held] == ["twin-held"] and held[0]["code"] == "no_admissible_plan"
    assert held[0]["first_request"]["code"] == "run_plan_held"  # refused before the provider
    assert gw.calls == 0
