from app.services.ai_analyzer import analyze_with_ai, deterministic_analysis, client
from app.services.policy_engine import decide
from app.services.risk_engine import assess_agent
from app.services.telemetry import fetch_agent, fetch_agent_events


def analyze_agent_security(agent_id: str):
    agent = fetch_agent(agent_id)
    events = fetch_agent_events(agent_id, limit=50)
    assessment = assess_agent(agent, events)
    decision = decide(agent, assessment)

    telemetry = {
        "recent_event_count": len(events),
        "events": events,
        "detectors": assessment["detection"]["detectors"],
    }

    fallback = deterministic_analysis(assessment["risk"], decision)
    analysis = analyze_with_ai(
        telemetry=telemetry,
        economic_metrics=assessment["cost"],
        fallback=fallback,
    )

    return {
        "agent_id": agent_id,
        "analysis_source": "gemini" if client is not None and analysis is not fallback else "deterministic",
        "ai_analysis": analysis.model_dump(),
        "economic_metrics": assessment["cost"],
        "risk": assessment["risk"],
    }
