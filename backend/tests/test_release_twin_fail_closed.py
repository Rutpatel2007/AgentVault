"""Stage B: the Digital Twin fails closed. When no plan passes both the twin's policy and the gateway's own
checks, the run is HELD: its budget row is created already held ($0), every request in it (and in its child
runs) is refused before the provider, the rejected alternatives are stored, and only an authorized operator
can release it (approve one plan, which becomes the enforced budget) or reject it. Exactly once, audited."""
from app.gateway import metering
from app.gateway.ledger import ledger
from tests.test_gateway import ADMIN, chat, gw, login_as, make_project  # noqa: F401

H = {"Authorization": f"Bearer {ADMIN}"}
STRICT_TWIN = {"max_cost": 2.0, "max_steps": 20, "max_tool_calls": 10, "max_retries": 3, "max_tokens": 80000,
               "min_quality": 80.0, "max_risk": 30.0}  # an operator-configured twin policy (the engine's old defaults)
MEDIUM = {"description": "Compare three proposals", "context_length": 6000, "complexity_level": "medium"}
SIMPLE = {"description": "Summarise one ticket", "context_length": 2000, "complexity_level": "simple"}


def reg(client, key, run_id, task, **kw):
    return client.post("/v1/dow/runs", json={"run_id": run_id, "task": task, **kw}, headers={"Authorization": f"Bearer {key}"})


def test_held_run_blocks_every_request_before_the_provider(client, gw):
    p, key = make_project(twin_policy=STRICT_TWIN)
    r = reg(client, key, "job", MEDIUM, enforce=True)
    assert r.status_code == 409
    dow = r.json()["error"]["dow"]
    assert dow["action"] == "HOLD" and dow["status"] == "held"
    assert {a["plan_name"] for a in dow["rejected_alternatives"]} == {"Cost Optimized Plan", "Balanced Plan",
                                                                       "Quality Optimized Plan"}
    assert all(a["reasons"] for a in dow["rejected_alternatives"])
    calls = gw.calls
    for headers in ({"X-DoW-Run": "job"}, {"X-DoW-Run": "child", "X-DoW-Parent-Run": "job"}):
        c = chat(client, key, "[mock:tokens=5]", headers=headers, max_tokens=10)
        assert c.status_code == 409 and c.json()["error"]["code"] == "run_plan_held", c.text
        assert c.headers["X-DoW-Action"] == "HOLD"
    assert gw.calls == calls  # the provider was never contacted
    held = client.get(f"/admin/projects/{p['id']}/held-runs", headers=H).json()
    assert [x["run_id"] for x in held] == ["job"]
    st = client.get("/v1/dow/run-plans/job", headers={"Authorization": f"Bearer {key}"}).json()
    assert st["status"] == "held" and st["enforced"] is False
    audit = [a["action"] for a in client.get(f"/admin/projects/{p['id']}/audit", headers=H).json()["events"]]
    assert "run.held_no_admissible_plan" in audit


def test_budget_editing_cannot_release_a_held_run(client, gw):
    p, key = make_project(twin_policy=STRICT_TWIN)
    assert reg(client, key, "job", MEDIUM).status_code == 409
    r = client.put(f"/admin/projects/{p['id']}/budgets", headers=H,
                   json={"scope_type": "run", "scope_key": "job", "status": "active", "limit_usd": 5})
    assert r.status_code == 409
    assert ledger.run_row(p["id"], "job")["status"] == "held"


def test_operator_approves_a_plan_once_and_its_budget_is_enforced(client, gw):
    p, key = make_project(twin_policy=STRICT_TWIN)
    assert reg(client, key, "job", MEDIUM, margin=1.5).status_code == 409
    url = f"/admin/projects/{p['id']}/runs/job/resolve"
    bad = client.post(url, headers=H, json={"decision": "approve_plan", "plan_name": "Quality Optimized Plan"})
    assert bad.status_code == 400 and bad.json()["detail"]["code"] == "plan_violates_gateway_policy"
    ok = client.post(url, headers=H, json={"decision": "approve_plan", "plan_name": "Balanced Plan", "note": "ok"})
    assert ok.status_code == 200, ok.text
    v = ok.json()
    assert v["status"] == "open" and v["plan_name"] == "Balanced Plan" and v["enforced"]
    assert v["selection"]["basis"] == "operator_approved" and v["resolved_by"] == "bootstrap-admin"
    assert "operator override of twin policy" in v["resolution"]["note"]
    row = ledger.run_row(p["id"], "job")
    assert row["status"] == "active" and row["limit_micros"] == metering.micros(v["run_limit_usd"])
    # replay / double decision is refused
    again = client.post(url, headers=H, json={"decision": "reject"})
    assert again.status_code == 409 and again.json()["detail"]["code"] == "not_held"
    assert chat(client, key, "[mock:tokens=5]", headers={"X-DoW-Run": "job"}, max_tokens=10).status_code == 200
    audit = client.get(f"/admin/projects/{p['id']}/audit", headers=H).json()["events"]
    ev = next(a for a in audit if a["action"] == "run.plan_approved")
    assert ev["actor"] == "bootstrap-admin" and ev["details"]["plan_name"] == "Balanced Plan"


def test_rejected_run_stays_blocked_and_viewers_cannot_resolve(client, gw):
    p, key = make_project(twin_policy=STRICT_TWIN)
    assert reg(client, key, "job", MEDIUM).status_code == 409
    r = client.post(f"/admin/projects/{p['id']}/runs/job/resolve", headers=login_as(client, "vera", "viewer"),
                    json={"decision": "approve_plan", "plan_name": "Balanced Plan"})
    assert r.status_code == 403
    r = client.post(f"/admin/projects/{p['id']}/runs/job/resolve", headers=H, json={"decision": "reject", "note": "no"})
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    c = chat(client, key, "x", headers={"X-DoW-Run": "job"}, max_tokens=10)
    assert c.status_code == 403 and c.json()["error"]["code"] == "budget_killed"


def test_project_twin_policy_makes_plans_admissible_and_clients_cannot_loosen_it(client, gw):
    p, key = make_project(twin_policy=STRICT_TWIN)
    r = client.patch(f"/admin/projects/{p['id']}", headers=H, json={"twin_policy": {"max_tokens": 150000}})
    assert r.status_code == 200, r.text
    ok = reg(client, key, "job", MEDIUM, enforce=True)
    assert ok.status_code == 200 and ok.json()["plan_name"] == "Balanced Plan"
    assert ok.json()["selection"]["basis"] == "twin_recommended"
    # a body field cannot carry policy: unknown fields are ignored, the project's policy rules
    r2 = reg(client, key, "job2", {**MEDIUM, "max_tokens": 10**9})
    assert r2.status_code == 200
    bad = client.patch(f"/admin/projects/{p['id']}", headers=H, json={"twin_policy": {"max_tokenz": 1}})
    assert bad.status_code == 400


def test_gateway_policy_alone_can_hold_a_run(client, gw):
    # The twin admits the Balanced plan for a simple task, but the project cannot afford its enforced budget.
    p, key = make_project(budget_micros=1000)
    r = reg(client, key, "job", SIMPLE, enforce=True)
    assert r.status_code == 409
    rej = {a["plan_name"]: a["reasons"] for a in r.json()["error"]["dow"]["rejected_alternatives"]}
    assert any(x.startswith("gateway policy") for x in rej["Balanced Plan"])


def test_calibration_only_ever_raises_bounds():
    from app.gateway import twin_link
    plans = [{"upper_micros": 100}]
    hist = [{"status": "completed", "actual_micros": 300, "predicted_micros": 100, "task": {"complexity_level": "simple"}}] * 25
    info = twin_link.calibrate(plans, hist, {"complexity_level": "simple"})
    assert info["applied"] and plans[0]["upper_micros"] == 300 and plans[0]["uncalibrated_upper_micros"] == 100
    plans = [{"upper_micros": 100}]
    low = [dict(h, actual_micros=10) for h in hist]
    assert not twin_link.calibrate(plans, low, {"complexity_level": "simple"})["applied"] and plans[0]["upper_micros"] == 100
    few = twin_link.calibrate([{"upper_micros": 1}], hist[:3], {"complexity_level": "simple"})
    assert not few["applied"] and few["observed_runs"] == 3
    other = twin_link.calibrate([{"upper_micros": 1}], hist, {"complexity_level": "complex"})
    assert other["observed_runs"] == 0


def test_accuracy_reports_error_by_workload_type():
    from app.gateway import twin_link
    rows = [{"status": "completed", "actual_micros": 120, "predicted_micros": 100, "lower_micros": 90,
             "upper_micros": 130, "plan_name": "Balanced Plan", "task": {"complexity_level": "simple"}}] * 3 + \
           [{"status": "completed", "actual_micros": 900, "predicted_micros": 100, "lower_micros": 90,
             "upper_micros": 130, "plan_name": "Balanced Plan", "task": {"complexity_level": "complex"}}]
    acc = twin_link.accuracy(rows)
    assert set(acc["by_workload_type"]) == {"simple / Balanced Plan", "complex / Balanced Plan"}
    assert acc["by_workload_type"]["complex / Balanced Plan"]["underestimation_rate"] == 1.0
    assert acc["sufficient_data"] is False


def test_without_a_twin_policy_the_engine_defaults_are_advisory_and_the_cheapest_admissible_plan_runs(client, gw):
    """The engine's built-in thresholds are a prototype default nobody chose: with no twin_policy configured they are
    recorded but do not hold runs (they rejected every medium and complex task, which held legitimate work). The
    gateway's hard checks still apply, and a configured policy still fails closed (tests above)."""
    p, key = make_project()
    r = reg(client, key, "free", MEDIUM, enforce=True)
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["selection"]["basis"] == "cheapest_admissible_no_twin_policy" and v["plan_name"] == "Cost Optimized Plan"
    assert all(pl["twin_policy"]["enforced"] is False for pl in v["plans"])
    assert any(not pl["twin_policy"]["admissible"] for pl in v["plans"])  # the advisory verdict is still recorded
    # gateway hard checks still hold the run when nothing fits the project's money
    p2, key2 = make_project(budget_micros=10)
    assert reg(client, key2, "poor", MEDIUM).status_code == 409
