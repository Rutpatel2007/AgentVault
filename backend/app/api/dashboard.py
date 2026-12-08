from datetime import datetime, timezone

from fastapi import APIRouter

from app.db.supabase import supabase
from app.services.anomaly_detector import DETECTOR_TYPES
from app.services.policy_engine import policy_rules
from app.services.risk_engine import assess_agent
from app.utils.pricing import event_cost

router = APIRouter(
    prefix="/dashboard",
    tags=["Dashboard"],
)

RECENT_LIMIT = 200


def _rows(table: str, order_field: str = "timestamp", limit: int | None = None) -> list[dict]:
    query = supabase.table(table).select("*").order(order_field, desc=True)
    if limit:
        query = query.limit(limit)
    try:
        return query.execute().data or []
    except Exception:
        return []


@router.get("/overview")
def get_dashboard_overview():
    """Everything the control plane shows, computed from stored telemetry. No demo data:
    an empty database yields an empty dashboard."""
    now = datetime.now(timezone.utc)
    agents = _rows("agents", order_field="created_at")
    all_events = _rows("usage_events")

    events_by_agent: dict[str, list[dict]] = {}
    for e in all_events:
        events_by_agent.setdefault(str(e.get("agent_id")), []).append(e)

    names = {str(a.get("id")): a.get("name") for a in agents}

    enriched_agents = []
    for ag in agents:
        assessment = assess_agent(ag, events_by_agent.get(str(ag.get("id")), []), now=now)
        cost, risk = assessment["cost"], assessment["risk"]
        enriched_agents.append({
            **ag,
            "actual_spend": cost["total_spend"],
            "remaining_budget": cost["remaining_budget"],
            "budget_utilization": cost["budget_utilization"],
            "burn_rate": cost["burn_rate_per_hour"],  # USD per hour
            "projected_1h": cost["projected_cost_1h"],
            "projected_24h": cost["projected_cost_24h"],
            "time_to_exhaustion": cost["time_to_exhaustion_minutes"],  # minutes, None = not burning
            "risk_score": risk["risk_score"],
            "risk_level": risk["risk_level"].lower(),
            "risk_factors": risk["risk_factors"],
            "attack_detected": risk["attack_detected"],
            "active_detections": [
                {"attack_type": DETECTOR_TYPES.get(k, k), "severity": d["score"], "description": d["message"]}
                for k, d in assessment["detection"]["detectors"].items() if d["detected"]
            ],
        })

    usage_events = []
    for e in all_events[:RECENT_LIMIT]:
        meta = e.get("metadata") or {}
        usage_events.append({
            **e,
            "agent_name": names.get(str(e.get("agent_id")), e.get("agent_id")),
            "provider": e.get("provider") or meta.get("provider") or "unknown",
            "operation": e.get("operation") or meta.get("operation") or "unknown",
            "actual_cost": event_cost(e),
        })

    attack_events = [
        {**a, "agent_name": names.get(str(a.get("agent_id")), a.get("agent_id"))}
        for a in _rows("attack_events", limit=RECENT_LIMIT)
    ]
    policy_actions = _rows("policy_actions", limit=RECENT_LIMIT)

    total_spend = sum(a["actual_spend"] for a in enriched_agents)
    total_budget = sum(float(a.get("budget") or 0) for a in enriched_agents)

    return {
        "generated_at": now.isoformat(),
        "agents": enriched_agents,
        "usage_events": usage_events,
        "attack_events": attack_events,
        "policy_actions": policy_actions,
        "policy_rules": policy_rules(),
        "summary": {
            "total_spend": round(total_spend, 4),
            "total_budget": round(total_budget, 2),
            "active_agents": sum(1 for a in enriched_agents if a.get("status", "active") == "active"),
            "total_events": len(all_events),
            "agents_under_attack": sum(1 for a in enriched_agents if a["attack_detected"]),
            "blocked_actions": sum(1 for pa in policy_actions if str(pa.get("action")).lower() == "block"),
            "allowed_actions": sum(1 for pa in policy_actions if str(pa.get("action")).lower() == "allow"),
        },
    }
