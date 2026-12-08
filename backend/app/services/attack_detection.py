"""Turns detector output into attack_events records."""
import logging
from datetime import datetime, timezone

from app.db.supabase import supabase
from app.services.anomaly_detector import DETECTOR_TYPES
from app.services.risk_engine import assess_agent
from app.services.telemetry import fetch_agent, fetch_agent_events

logger = logging.getLogger("attacks")


def build_attack_events(agent: dict, assessment: dict) -> list[dict]:
    detection = assessment["detection"]
    cost = assessment["cost"]
    now = datetime.now(timezone.utc).isoformat()
    excess = detection["detectors"]["cost_acceleration"]["evidence"].get("excess_cost_per_hour")
    out = []
    for key, d in detection["detectors"].items():
        if not d["detected"]:
            continue
        out.append({
            "agent_id": agent["id"],
            "timestamp": now,
            "attack_type": DETECTOR_TYPES.get(key, key),
            "severity": d["score"],
            "confidence": detection["confidence"],
            "details": {
                "detector": key,
                "description": d["message"],
                "evidence": d["evidence"],
                # Spend avoided per hour if the anomalous rate is stopped now.
                "estimated_exposure_per_hour": excess if excess is not None else cost["projected_cost_1h"],
            },
        })
    return out


def scan_agent(agent_id: str, persist: bool = True) -> dict:
    agent = fetch_agent(agent_id)
    assessment = assess_agent(agent, fetch_agent_events(agent_id, limit=500))
    attacks = build_attack_events(agent, assessment)
    stored: list = []
    if persist and attacks:
        try:
            stored = supabase.table("attack_events").insert(attacks).execute().data or []
        except Exception as exc:
            logger.warning("Could not record attack events: %s", exc)
    return {
        "agent_id": agent_id,
        "attack_detected": bool(attacks),
        "attacks": stored or attacks,
        "risk": assessment["risk"],
        "detectors": assessment["detection"]["detectors"],
    }


def attack_history(agent_id: str, limit: int = 100) -> list[dict]:
    res = (
        supabase.table("attack_events").select("*").eq("agent_id", agent_id)
        .order("timestamp", desc=True).limit(limit).execute()
    )
    return res.data or []
