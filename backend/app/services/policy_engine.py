"""
Maps an agent's risk assessment to an enforcement action and records it.

Score bands: <30 ALLOW, <60 WARN, <80 THROTTLE, <95 RESTRICT, else BLOCK.
Projected spend that would exhaust the remaining budget within the hour always BLOCKs.
THROTTLE/RESTRICT recommend downgrading to the most capable cheaper model.
"""
import logging
from datetime import datetime, timezone
from typing import Optional

from app.db.supabase import supabase
from app.services.risk_engine import assess_agent
from app.services.telemetry import fetch_agent, fetch_agent_events
from app.utils.pricing import cheaper_models

logger = logging.getLogger("policy")

ACTION_BANDS = [
    (30, "ALLOW", "Agent behavior is within normal operating parameters."),
    (60, "WARN", "Anomalous behavior detected. Continue monitoring."),
    (80, "THROTTLE", "High-risk behavior detected. Reduce request frequency."),
    (95, "RESTRICT", "Severe economic risk detected. Restrict agent capabilities."),
    (101, "BLOCK", "Critical economic threat detected. Block agent activity."),
]


def policy_rules() -> list[dict]:
    """The rules this engine enforces, for display in the dashboard."""
    rules = []
    lower = 0
    for bound, action, _ in ACTION_BANDS:
        upper = min(bound, 100)
        rules.append({"condition": f"Risk score {lower}–{upper}", "action": action})
        lower = bound
    rules.append({"condition": "Projected 1h spend > remaining budget", "action": "BLOCK"})
    rules.append({"condition": "THROTTLE / RESTRICT", "action": "MODEL_DOWNGRADE"})
    return rules


def decide(agent: dict, assessment: dict) -> dict:
    risk = assessment["risk"]
    cost = assessment["cost"]
    score = risk["risk_score"]

    action, reason = next((a, r) for bound, a, r in ACTION_BANDS if score < bound)
    triggered = [
        d["message"] for d in assessment["detection"]["detectors"].values() if d["detected"]
    ]

    if cost["remaining_budget"] > 0 and cost["projected_cost_1h"] > cost["remaining_budget"]:
        action = "BLOCK"
        reason = (f"Projected 1h spend ${cost['projected_cost_1h']:.4f} exceeds remaining budget "
                  f"${cost['remaining_budget']:.4f}.")
    elif cost["budget"] > 0 and cost["remaining_budget"] <= 0:
        action = "BLOCK"
        reason = f"Budget of ${cost['budget']:.2f} is exhausted (spent ${cost['total_spend']:.4f})."

    downgrade_to = None
    if action in ("THROTTLE", "RESTRICT"):
        options = cheaper_models(agent.get("model"))
        downgrade_to = options[-1] if options else None  # most capable of the cheaper models

    return {
        "risk_score": score,
        "risk_level": risk["risk_level"],
        "action": action,
        "model_downgrade": downgrade_to is not None,
        "downgrade_to": downgrade_to,
        "reason": reason,
        "triggered_detectors": triggered,
    }


def record_policy_action(agent_id: str, decision: dict) -> Optional[dict]:
    row = {
        "agent_id": agent_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "action": decision["action"].lower(),
        "reason": decision["reason"] + (" " + " ".join(decision["triggered_detectors"]) if decision.get("triggered_detectors") else ""),
        "risk_score": decision["risk_score"],
        "metadata": {
            "risk_level": decision.get("risk_level"),
            "downgrade_to": decision.get("downgrade_to"),
            **(decision.get("metadata") or {}),
        },
    }
    try:
        res = supabase.table("policy_actions").insert(row).execute()
        return res.data[0] if res.data else None
    except Exception as exc:  # persistence must never block enforcement
        logger.warning("Could not record policy action: %s", exc)
        return None


def evaluate_policy(agent_id: str, persist: bool = True) -> dict:
    agent = fetch_agent(agent_id)
    events = fetch_agent_events(agent_id, limit=500)
    assessment = assess_agent(agent, events)
    decision = decide(agent, assessment)
    if persist:
        record_policy_action(agent_id, decision)
    return {"agent_id": agent_id, **decision}
