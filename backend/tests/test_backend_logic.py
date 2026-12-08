from datetime import datetime, timedelta, timezone

import pytest

from app.services.anomaly_detector import run_detectors
from app.services.attack_simulator import SCENARIOS, build_scenario_events
from app.services.cost_engine import compute_cost_metrics
from app.services.policy_engine import cheaper_models, decide
from app.services.risk_engine import assess_agent, budget_risk
from app.utils.pricing import calculate_event_cost, calculate_token_cost, get_model_pricing

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
MODEL = "gemini-2.5-flash"

EXPECTED_DETECTOR = {
    "request_flood": "request_flood",
    "token_explosion": "token_explosion",
    "tool_loop": "tool_abuse",
    "model_escalation": "model_escalation",
    "retry_storm": "retry_storm",
}


def steady_events(n=40, minutes=60, model=MODEL):
    step = timedelta(minutes=minutes / n)
    return [{
        "agent_id": "a", "timestamp": (NOW - minutes * timedelta(minutes=1) + i * step).isoformat(),
        "model": model, "input_tokens": 1000, "output_tokens": 300, "tool_calls": 1,
        "estimated_cost": calculate_token_cost(model, 1000, 300), "metadata": {},
    } for i in range(n)]


# ---------------------------------------------------------------- pricing
def test_unknown_model_priced_at_most_expensive_rate():
    assert get_model_pricing("not-a-real-model") == get_model_pricing("gemini-3.1-pro")
    assert calculate_token_cost("not-a-real-model", 1000, 0) > calculate_token_cost(MODEL, 1000, 0)


def test_tool_events_priced_per_unit():
    assert calculate_event_cost("serpapi", provider="serpapi", operation="search", units=3) == pytest.approx(0.03)


# ---------------------------------------------------------------- cost engine
def test_burn_rate_uses_trailing_window_not_all_history():
    old = steady_events()
    for e in old:  # same traffic, but a day ago
        e["timestamp"] = (datetime.fromisoformat(e["timestamp"]) - timedelta(days=1)).isoformat()
    m = compute_cost_metrics(old, budget=10, now=NOW)
    assert m["total_spend"] > 0
    assert m["burn_rate_per_minute"] == 0
    assert m["time_to_exhaustion_minutes"] is None


def test_exhaustion_time_from_burn_rate():
    m = compute_cost_metrics(steady_events(), budget=1.0, now=NOW)
    assert m["burn_rate_per_minute"] > 0
    expected = m["remaining_budget"] / m["burn_rate_per_minute"]
    assert m["time_to_exhaustion_minutes"] == pytest.approx(expected, rel=0.01)


def test_actual_cost_overrides_estimate():
    ev = steady_events(n=1)
    ev[0]["metadata"] = {"actual_cost": 0.5}
    assert compute_cost_metrics(ev, budget=1, now=NOW)["total_spend"] == 0.5


# ---------------------------------------------------------------- detectors
def test_steady_traffic_is_not_flagged():
    det = run_detectors(steady_events(), MODEL)
    assert not det["attack_detected"], {k: v["message"] for k, v in det["detectors"].items()}


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_each_scenario_trips_its_detector(scenario):
    events = build_scenario_events("a", MODEL, scenario, now=NOW)
    det = run_detectors(events, MODEL)
    key = EXPECTED_DETECTOR[scenario]
    assert det["detectors"][key]["detected"], det["detectors"][key]
    assert det["detectors"][key]["score"] >= 50


def test_flood_without_baseline_uses_absolute_ceiling():
    burst = [{"agent_id": "a", "timestamp": (NOW - timedelta(seconds=i * 2)).isoformat(), "model": MODEL,
              "input_tokens": 100, "output_tokens": 10, "tool_calls": 0, "estimated_cost": 0.0001} for i in range(150)]
    assert run_detectors(burst, MODEL)["detectors"]["request_flood"]["detected"]


# ---------------------------------------------------------------- risk + policy
def test_budget_risk_curve():
    assert budget_risk({"budget_utilization": 0.2, "time_to_exhaustion_minutes": None}) == 0
    assert budget_risk({"budget_utilization": 1.0, "time_to_exhaustion_minutes": None}) == 100
    assert budget_risk({"budget_utilization": 0.1, "time_to_exhaustion_minutes": 5}) == 100
    assert budget_risk({"budget_utilization": 0.1, "time_to_exhaustion_minutes": 60}) < 100


def test_policy_allows_steady_agent_and_restricts_attacked_one():
    agent = {"id": "a", "model": MODEL, "budget": 1000}
    calm = decide(agent, assess_agent(agent, steady_events(), now=NOW))
    assert calm["action"] == "ALLOW"

    attacked = decide(agent, assess_agent(agent, build_scenario_events("a", MODEL, "tool_loop", now=NOW), now=NOW))
    assert attacked["action"] in ("THROTTLE", "RESTRICT", "BLOCK")
    assert attacked["triggered_detectors"]


def test_policy_blocks_when_budget_exhausted():
    agent = {"id": "a", "model": MODEL, "budget": 0.001}
    d = decide(agent, assess_agent(agent, steady_events(), now=NOW))
    assert d["action"] == "BLOCK"


def test_throttle_recommends_cheaper_model():
    agent = {"id": "a", "model": "gemini-3.1-pro", "budget": 1000}
    d = decide(agent, assess_agent(agent, build_scenario_events("a", "gemini-3.1-pro", "request_flood", now=NOW), now=NOW))
    if d["action"] in ("THROTTLE", "RESTRICT"):
        assert d["downgrade_to"] in cheaper_models("gemini-3.1-pro")


# ---------------------------------------------------------------- API
def test_dashboard_is_empty_without_data(client):
    data = client.get("/dashboard/overview").json()
    assert data["agents"] == [] and data["usage_events"] == [] and data["policy_actions"] == []
    assert data["summary"]["total_spend"] == 0


def test_end_to_end_attack_flow(client):
    agent = client.post("/agents/", json={"name": "Bot", "model": MODEL, "budget": 50}).json()
    aid = agent["id"]
    assert client.post(f"/agents/{aid}/simulate", params={"scenario": "retry_storm"}).status_code == 200
    scan = client.post(f"/agents/{aid}/attacks/scan").json()
    assert "Retry Storm" in [a["attack_type"] for a in scan["attacks"]]
    client.post(f"/agents/{aid}/policy/evaluate")

    data = client.get("/dashboard/overview").json()
    row = data["agents"][0]
    assert row["actual_spend"] > 0 and row["burn_rate"] > 0 and row["attack_detected"]
    assert data["attack_events"] and data["policy_actions"]
    assert data["summary"]["agents_under_attack"] == 1


def test_events_endpoint_prices_with_shared_table(client):
    aid = client.post("/agents/", json={"name": "Bot", "model": MODEL, "budget": 5}).json()["id"]
    ev = client.post("/events/", json={"agent_id": aid, "model": MODEL, "input_tokens": 1_000_000,
                                       "output_tokens": 0, "tool_calls": 0, "latency_ms": 5}).json()
    assert ev["estimated_cost"] == pytest.approx(get_model_pricing(MODEL)["input_per_1m"])


def test_unknown_agent_is_404(client):
    assert client.get("/agents/missing/risk").status_code == 404
    assert client.get("/agents/missing/usage").status_code == 404
    assert client.post("/agents/missing/simulate").status_code == 404


def test_ai_analysis_falls_back_to_deterministic(client):
    aid = client.post("/agents/", json={"name": "Bot", "model": MODEL, "budget": 5}).json()["id"]
    client.post(f"/agents/{aid}/simulate", params={"scenario": "tool_loop"})
    res = client.get(f"/agents/{aid}/ai-analysis").json()
    assert res["analysis_source"] == "deterministic"
    assert res["ai_analysis"]["attack_detected"] is True
    assert res["ai_analysis"]["recommended_action"] in ("THROTTLE", "RESTRICT", "BLOCK")


def test_firewall_decisions_are_attributed_to_agent(client):
    aid = client.post("/agents/", json={"name": "Bot", "model": MODEL, "budget": 5}).json()["id"]
    session = client.post("/digital-twin/runtime/start", json={"task": {"description": "x"}, "agent_id": aid}).json()
    dec = client.post("/digital-twin/runtime/authorize-action", json={
        "execution_id": session["execution_id"], "action_type": "tool_call", "provider": "unknown_vendor"}).json()
    assert dec["decision"] == "BLOCK"
    actions = client.get("/dashboard/overview").json()["policy_actions"]
    assert actions[0]["action"] == "block" and actions[0]["agent_id"] == aid
    assert client.get("/digital-twin/runtime/ledger-state/nope").status_code == 404
