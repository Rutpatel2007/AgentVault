"""
Combined economic risk score (0-100).

  risk = 0.65 * strongest attack signal
       + 0.15 * second-strongest signal   (corroboration across detectors)
       + 0.20 * budget risk

Budget risk is the larger of utilization risk (0 at 50% of budget, 100 at 100%) and
exhaustion risk (100 when the current burn would empty the budget within 15 minutes,
decaying exponentially as time-to-exhaustion grows).
"""
import math
from datetime import datetime
from typing import Optional

from app.services.anomaly_detector import run_detectors
from app.services.cost_engine import compute_cost_metrics
from app.services.telemetry import fetch_agent, fetch_agent_events

WEIGHTS = {"primary": 0.65, "secondary": 0.15, "budget": 0.20}
EXHAUSTION_CRITICAL_MIN = 15.0
EXHAUSTION_DECAY_MIN = 90.0
LEVELS = [(30, "LOW"), (60, "MEDIUM"), (80, "HIGH"), (101, "CRITICAL")]


def budget_risk(cost: dict) -> float:
    util = cost.get("budget_utilization")
    util_risk = 0.0 if util is None else 100 * min(1.0, max(0.0, (util - 0.5) / 0.5))
    tte = cost.get("time_to_exhaustion_minutes")
    if tte is None:
        tte_risk = 0.0
    elif tte <= EXHAUSTION_CRITICAL_MIN:
        tte_risk = 100.0
    else:
        tte_risk = 100 * math.exp(-(tte - EXHAUSTION_CRITICAL_MIN) / EXHAUSTION_DECAY_MIN)
    return round(max(util_risk, tte_risk), 1)


def risk_level(score: float) -> str:
    return next(level for bound, level in LEVELS if score < bound)


def compute_risk(detection: dict, cost: dict) -> dict:
    scores = {name: d["score"] for name, d in detection["detectors"].items()}
    ordered = sorted(scores.values(), reverse=True) + [0, 0]
    b_risk = budget_risk(cost)
    score = WEIGHTS["primary"] * ordered[0] + WEIGHTS["secondary"] * ordered[1] + WEIGHTS["budget"] * b_risk
    score = round(min(100.0, max(0.0, score)), 2)
    return {
        "risk_score": score,
        "risk_level": risk_level(score),
        "risk_factors": {**scores, "budget_risk": b_risk},
        "attack_detected": detection["attack_detected"],
        "detection_confidence": detection["confidence"],
        "economic_metrics": {
            "total_spend": cost["total_spend"],
            "burn_rate_per_minute": cost["burn_rate_per_minute"],
            "projected_cost_1h": cost["projected_cost_1h"],
            "projected_cost_24h": cost["projected_cost_24h"],
            "time_to_exhaustion_minutes": cost["time_to_exhaustion_minutes"],
            "remaining_budget": cost["remaining_budget"],
            "budget_utilization": cost["budget_utilization"],
        },
    }


def assess_agent(agent: dict, events: list[dict], now: Optional[datetime] = None) -> dict:
    """Pure assessment from already-loaded data: cost metrics, detectors, risk."""
    cost = compute_cost_metrics(events, float(agent.get("budget") or 0), now=now)
    detection = run_detectors(events, agent.get("model"))
    risk = compute_risk(detection, cost)
    return {"cost": cost, "detection": detection, "risk": risk}


def calculate_risk_score(agent_id: str, now: Optional[datetime] = None) -> dict:
    agent = fetch_agent(agent_id)
    events = fetch_agent_events(agent_id, limit=500)
    assessment = assess_agent(agent, events, now)
    return {"agent_id": agent_id, **assessment["risk"], "detectors": assessment["detection"]["detectors"]}
