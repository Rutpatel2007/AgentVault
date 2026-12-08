# app/services/cost_engine.py
"""
Economic metrics for an agent, computed from its usage telemetry.

Burn rate is measured over a trailing window (default 60 minutes) ending now, so an agent
that stopped spending hours ago reports zero burn instead of an average over all history.
"""
from datetime import datetime, timedelta, timezone
from typing import Optional

from app.services.telemetry import fetch_agent, fetch_agent_events, normalize_events

BURN_WINDOW_MINUTES = 60
MIN_WINDOW_MINUTES = 1.0


def compute_cost_metrics(
    events: list[dict],
    budget: float,
    now: Optional[datetime] = None,
    window_minutes: float = BURN_WINDOW_MINUTES,
) -> dict:
    now = now or datetime.now(timezone.utc)
    evs = normalize_events(events)

    total_spend = sum(e["_cost"] for e in evs)
    remaining_budget = max(budget - total_spend, 0.0)

    window_start = now - timedelta(minutes=window_minutes)
    window = [e for e in evs if window_start <= e["_ts"] <= now]

    if window:
        # Measure over the part of the window that actually has activity, so a burst that
        # began 2 minutes ago is not diluted across a full hour.
        span = (now - window[0]["_ts"]).total_seconds() / 60
        minutes = min(window_minutes, max(span, MIN_WINDOW_MINUTES))
        cost_per_minute = sum(e["_cost"] for e in window) / minutes
        requests_per_minute = len(window) / minutes
        tokens_per_minute = sum(e["_tokens"] for e in window) / minutes
    else:
        cost_per_minute = requests_per_minute = tokens_per_minute = 0.0

    if cost_per_minute > 0:
        time_to_exhaustion = remaining_budget / cost_per_minute
    else:
        time_to_exhaustion = None

    utilization = (total_spend / budget) if budget > 0 else None

    return {
        "total_spend": round(total_spend, 4),
        "budget": round(budget, 4),
        "remaining_budget": round(remaining_budget, 4),
        "budget_utilization": round(utilization, 4) if utilization is not None else None,
        "burn_rate_per_minute": round(cost_per_minute, 6),
        "burn_rate_per_hour": round(cost_per_minute * 60, 4),
        "requests_per_minute": round(requests_per_minute, 2),
        "tokens_per_minute": round(tokens_per_minute, 2),
        "cost_per_minute": round(cost_per_minute, 6),
        "projected_cost_1h": round(cost_per_minute * 60, 4),
        "projected_cost_24h": round(cost_per_minute * 60 * 24, 4),
        "time_to_exhaustion_minutes": (
            round(time_to_exhaustion, 2) if time_to_exhaustion is not None else None
        ),
        "event_count": len(evs),
        "window_event_count": len(window),
        "window_minutes": window_minutes,
    }


def calculate_cost_metrics(agent_id: str, now: Optional[datetime] = None) -> dict:
    agent = fetch_agent(agent_id)
    events = fetch_agent_events(agent_id, limit=None)
    metrics = compute_cost_metrics(events, float(agent.get("budget") or 0), now=now)
    return {"agent_id": agent_id, **metrics}
