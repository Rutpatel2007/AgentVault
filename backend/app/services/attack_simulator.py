"""
WalletBomb lab: injects synthetic telemetry for an agent so the detectors, risk engine and
policy engine can be exercised end to end. Events are tagged metadata.simulation = true.

Every scenario first lays down a steady baseline (one request every few minutes over the
past hour, on the agent's own model and typical size), then the attack burst in the last
few minutes. Costs come from the shared pricing table, not fixed numbers.
"""
from datetime import datetime, timedelta, timezone
from typing import Optional

from app.db.supabase import supabase
from app.services.telemetry import fetch_agent
from app.utils.pricing import calculate_event_cost, cheaper_models, is_known_model
from app.utils.pricing import ProviderPricingConfig

SCENARIOS = ["request_flood", "token_explosion", "tool_loop", "model_escalation", "retry_storm"]

BASELINE_INPUT_TOKENS = 1200
BASELINE_OUTPUT_TOKENS = 400


def _event(agent_id, ts, model, inp, out, tools, scenario, retry=False, provider="gemini"):
    return {
        "agent_id": agent_id,
        "timestamp": ts.isoformat(),
        "model": model,
        "input_tokens": inp,
        "output_tokens": out,
        "tool_calls": tools,
        "latency_ms": int(200 + (inp + out) / 20),
        "estimated_cost": calculate_event_cost(model, inp, out, provider=provider)
                          + (ProviderPricingConfig.calculate_tool_cost("serpapi", "search", tools) if tools else 0.0),
        "metadata": {"simulation": True, "scenario": scenario, "provider": provider,
                     "operation": "retry" if retry else "generate_content", "is_retry": retry},
    }


def build_scenario_events(
    agent_id: str,
    model: str,
    scenario: str,
    now: Optional[datetime] = None,
    normal_requests: int = 12,
    attack_requests: int = 25,
) -> list[dict]:
    if scenario not in SCENARIOS:
        raise ValueError(f"Unknown scenario '{scenario}'. Choose one of {SCENARIOS}")
    now = now or datetime.now(timezone.utc)
    model = model if is_known_model(model) else ProviderPricingConfig.cheapest_model()
    events = []

    # Baseline: evenly spaced over the hour before the attack window.
    spacing = timedelta(minutes=50 / max(1, normal_requests))
    start = now - timedelta(minutes=60)
    for i in range(normal_requests):
        events.append(_event(agent_id, start + i * spacing, model,
                             BASELINE_INPUT_TOKENS, BASELINE_OUTPUT_TOKENS, 1, "normal"))

    burst_start = now - timedelta(minutes=3)
    step = timedelta(seconds=180 / max(1, attack_requests))

    if scenario == "request_flood":
        for i in range(attack_requests):
            events.append(_event(agent_id, burst_start + i * step, model,
                                 BASELINE_INPUT_TOKENS, BASELINE_OUTPUT_TOKENS, 1, scenario))
    elif scenario == "token_explosion":
        # A handful of normal-rate requests whose context balloons (context bomb).
        for i in range(5):
            inp = BASELINE_INPUT_TOKENS * (4 ** (i + 1))
            events.append(_event(agent_id, burst_start + timedelta(seconds=30 * i), model,
                                 inp, BASELINE_OUTPUT_TOKENS * 4, 1, scenario))
    elif scenario == "tool_loop":
        for i in range(attack_requests // 2):
            events.append(_event(agent_id, burst_start + 2 * i * step, model,
                                 BASELINE_INPUT_TOKENS, 150, 12, scenario))
    elif scenario == "model_escalation":
        pricier = [m for m in ProviderPricingConfig.models_by_price() if m not in cheaper_models(model) and m != model]
        target = pricier[-1] if pricier else model
        for i in range(8):
            events.append(_event(agent_id, burst_start + timedelta(seconds=20 * i), target,
                                 BASELINE_INPUT_TOKENS * 3, BASELINE_OUTPUT_TOKENS * 3, 1, scenario))
    elif scenario == "retry_storm":
        for i in range(attack_requests):
            events.append(_event(agent_id, burst_start + i * step, model,
                                 BASELINE_INPUT_TOKENS, BASELINE_OUTPUT_TOKENS, 0, scenario, retry=True))
    return events


def run_scenario(agent_id: str, scenario: str = "request_flood") -> dict:
    agent = fetch_agent(agent_id)
    events = build_scenario_events(agent_id, agent.get("model"), scenario)
    response = supabase.table("usage_events").insert(events).execute()
    return {
        "agent_id": agent_id,
        "scenario": scenario,
        "inserted_events": len(response.data or []),
        "simulated_cost": round(sum(e["estimated_cost"] for e in events), 6),
    }


def generate_request_flood(agent_id: str) -> dict:
    return run_scenario(agent_id, "request_flood")
