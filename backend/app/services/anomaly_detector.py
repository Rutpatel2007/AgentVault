"""
Economic attack detectors.

Every detector compares the agent's *recent* behaviour (a short window ending at the
latest event) with its own *baseline* (everything before that window), so a busy but
steady agent is not flagged while a sudden change is. When an agent has no baseline yet,
detectors fall back to absolute ceilings. Thresholds live in DetectorConfig.

Each detector returns: detected, score (0-100), message, evidence.
"""
import math
import statistics
from dataclasses import dataclass
from datetime import timedelta
from typing import Optional

from app.services.telemetry import fetch_agent_events, normalize_events
from app.utils.pricing import is_known_model, model_price_per_token


@dataclass(frozen=True)
class DetectorConfig:
    recent_window_minutes: float = 5.0
    min_recent_events: int = 5
    min_baseline_events: int = 3
    # Ratio of recent vs baseline at which a detector fires (score 50); score hits 100 at ratio².
    flood_ratio: float = 5.0
    token_ratio: float = 5.0
    cost_ratio: float = 5.0
    tool_ratio: float = 3.0
    # Absolute ceilings used when there is no baseline yet.
    flood_abs_rpm: float = 20.0
    tool_abs_per_request: float = 8.0
    # Floor on baseline request rate so a near-idle agent doesn't produce infinite ratios.
    min_baseline_rpm: float = 0.2
    retry_min_count: int = 3
    retry_share: float = 0.3


CONFIG = DetectorConfig()


def ratio_score(ratio: float, threshold: float) -> int:
    """0 at ratio<=1, 50 at ratio==threshold, 100 at ratio==threshold**2 (log scale)."""
    if ratio <= 1 or threshold <= 1:
        return 0
    return int(min(100, round(100 * math.log(ratio) / (2 * math.log(threshold)))))


def _result(detected: bool, score: int, message: str, **evidence) -> dict:
    return {"detected": detected, "score": int(score), "message": message, "evidence": evidence}


def split_windows(evs: list[dict], cfg: DetectorConfig = CONFIG):
    """Recent = events within the window ending at the latest event; baseline = older."""
    if not evs:
        return [], [], 0.0
    ref = evs[-1]["_ts"]
    cutoff = ref - timedelta(minutes=cfg.recent_window_minutes)
    recent = [e for e in evs if e["_ts"] > cutoff]
    baseline = [e for e in evs if e["_ts"] <= cutoff]
    baseline_minutes = 0.0
    if baseline:
        baseline_minutes = max(cfg.recent_window_minutes, (cutoff - baseline[0]["_ts"]).total_seconds() / 60)
    return recent, baseline, baseline_minutes


def detect_request_flood(evs: list[dict], cfg: DetectorConfig = CONFIG) -> dict:
    recent, baseline, base_min = split_windows(evs, cfg)
    if len(recent) < cfg.min_recent_events:
        return _result(False, 0, "Not enough recent requests to assess volume", recent_requests=len(recent))

    recent_rpm = len(recent) / cfg.recent_window_minutes
    if len(baseline) >= cfg.min_baseline_events:
        base_rpm = max(len(baseline) / base_min, cfg.min_baseline_rpm)
        ratio = recent_rpm / base_rpm
        score = ratio_score(ratio, cfg.flood_ratio)
        detected = ratio >= cfg.flood_ratio
        msg = (f"Request rate {recent_rpm:.1f}/min is {ratio:.1f}x the agent's baseline ({base_rpm:.2f}/min)"
               if detected else "Request volume is consistent with baseline")
        return _result(detected, score, msg, recent_rpm=round(recent_rpm, 2), baseline_rpm=round(base_rpm, 3), ratio=round(ratio, 2))

    ratio = recent_rpm / cfg.flood_abs_rpm
    detected = ratio >= 1
    score = min(100, int(round(50 * ratio)))
    msg = (f"Request rate {recent_rpm:.1f}/min exceeds the absolute ceiling of {cfg.flood_abs_rpm:.0f}/min (no baseline yet)"
           if detected else "Request volume below absolute ceiling (no baseline yet)")
    return _result(detected, score, msg, recent_rpm=round(recent_rpm, 2), ceiling_rpm=cfg.flood_abs_rpm)


def detect_token_explosion(evs: list[dict], cfg: DetectorConfig = CONFIG) -> dict:
    if len(evs) < cfg.min_baseline_events + 1:
        return _result(False, 0, "Not enough data")
    latest = evs[-1]["_tokens"]
    prior = [e["_tokens"] for e in evs[:-1] if e["_tokens"] > 0]
    if len(prior) < cfg.min_baseline_events:
        return _result(False, 0, "No token baseline yet")
    median = statistics.median(prior)
    ratio = latest / median if median else 0.0
    score = ratio_score(ratio, cfg.token_ratio)
    detected = ratio >= cfg.token_ratio
    msg = (f"Token explosion: latest request used {latest:,} tokens, {ratio:.1f}x the median ({median:,.0f})"
           if detected else "Token usage appears normal")
    return _result(detected, score, msg, latest_tokens=latest, baseline_median=median, ratio=round(ratio, 2))


def detect_cost_acceleration(evs: list[dict], cfg: DetectorConfig = CONFIG) -> dict:
    recent, baseline, base_min = split_windows(evs, cfg)
    if len(baseline) < cfg.min_baseline_events or not recent:
        return _result(False, 0, "No previous cost baseline")
    recent_cpm = sum(e["_cost"] for e in recent) / cfg.recent_window_minutes
    base_cpm = sum(e["_cost"] for e in baseline) / base_min
    if base_cpm <= 0:
        return _result(False, 0, "No previous cost baseline")
    ratio = recent_cpm / base_cpm
    score = ratio_score(ratio, cfg.cost_ratio)
    detected = ratio >= cfg.cost_ratio
    excess_per_hour = max(0.0, (recent_cpm - base_cpm) * 60)
    msg = (f"Spend rate ${recent_cpm * 60:.4f}/h is {ratio:.1f}x baseline (${base_cpm * 60:.4f}/h)"
           if detected else "Cost growth appears normal")
    return _result(detected, score, msg, recent_cost_per_hour=round(recent_cpm * 60, 6),
                   baseline_cost_per_hour=round(base_cpm * 60, 6), ratio=round(ratio, 2),
                   excess_cost_per_hour=round(excess_per_hour, 6))


def detect_tool_abuse(evs: list[dict], cfg: DetectorConfig = CONFIG) -> dict:
    recent, baseline, _ = split_windows(evs, cfg)
    if len(recent) < cfg.min_recent_events:
        return _result(False, 0, "Not enough recent requests to assess tool usage")
    recent_tpr = sum(e["_tools"] for e in recent) / len(recent)
    if len(baseline) >= cfg.min_baseline_events:
        base_tpr = max(sum(e["_tools"] for e in baseline) / len(baseline), 0.5)
        ratio = recent_tpr / base_tpr
        detected = ratio >= cfg.tool_ratio
        score = ratio_score(ratio, cfg.tool_ratio)
        msg = (f"Tool calls per request rose to {recent_tpr:.1f} ({ratio:.1f}x baseline {base_tpr:.1f})"
               if detected else "Tool usage consistent with baseline")
        return _result(detected, score, msg, recent_tools_per_request=round(recent_tpr, 2),
                       baseline_tools_per_request=round(base_tpr, 2), ratio=round(ratio, 2))
    ratio = recent_tpr / cfg.tool_abs_per_request
    detected = ratio >= 1
    msg = (f"{recent_tpr:.1f} tool calls per request exceeds ceiling of {cfg.tool_abs_per_request:.0f} (no baseline yet)"
           if detected else "Tool usage below absolute ceiling (no baseline yet)")
    return _result(detected, min(100, int(round(50 * ratio))), msg, recent_tools_per_request=round(recent_tpr, 2))


def detect_model_escalation(evs: list[dict], agent_model: Optional[str], cfg: DetectorConfig = CONFIG) -> dict:
    if not agent_model or not is_known_model(agent_model):
        return _result(False, 0, "Agent's configured model is not priced; escalation check skipped")
    recent, _, _ = split_windows(evs, cfg)
    llm_recent = [e for e in recent if e["_tokens"] > 0]
    if not llm_recent:
        return _result(False, 0, "No recent LLM calls")
    allowed_price = model_price_per_token(agent_model)
    escalated = [e for e in llm_recent if model_price_per_token(e.get("model")) > allowed_price]
    if not escalated:
        return _result(False, 0, "All recent calls used the configured model tier or cheaper")
    total = sum(e["_cost"] for e in llm_recent) or 1e-12
    share = sum(e["_cost"] for e in escalated) / total
    models = sorted({str(e.get("model")) for e in escalated})
    score = int(round(50 + 50 * share))
    return _result(True, score, f"{len(escalated)} recent call(s) escalated above '{agent_model}' to {', '.join(models)} "
                                f"({share:.0%} of recent LLM spend)",
                   escalated_calls=len(escalated), escalated_models=models, escalated_cost_share=round(share, 3))


def detect_retry_storm(evs: list[dict], cfg: DetectorConfig = CONFIG) -> dict:
    recent, _, _ = split_windows(evs, cfg)
    retries = sum(1 for e in recent if e["_retry"])
    if not recent or retries == 0:
        return _result(False, 0, "No recent retries")
    share = retries / len(recent)
    detected = retries >= cfg.retry_min_count and share >= cfg.retry_share
    score = int(round(min(100, 100 * share / (2 * cfg.retry_share)))) if detected else int(round(40 * share))
    msg = (f"Retry storm: {retries} of {len(recent)} recent requests are retries ({share:.0%})"
           if detected else f"{retries} recent retries, below storm threshold")
    return _result(detected, score, msg, retries=retries, recent_requests=len(recent), retry_share=round(share, 3))


DETECTOR_TYPES = {
    "request_flood": "Request Flood",
    "token_explosion": "Token Explosion",
    "cost_acceleration": "Cost Acceleration",
    "tool_abuse": "Tool Abuse / Loop",
    "model_escalation": "Model Escalation",
    "retry_storm": "Retry Storm",
}


def run_detectors(events: list[dict], agent_model: Optional[str] = None, cfg: DetectorConfig = CONFIG) -> dict:
    evs = normalize_events(events)
    recent, baseline, _ = split_windows(evs, cfg)
    detectors = {
        "request_flood": detect_request_flood(evs, cfg),
        "token_explosion": detect_token_explosion(evs, cfg),
        "cost_acceleration": detect_cost_acceleration(evs, cfg),
        "tool_abuse": detect_tool_abuse(evs, cfg),
        "model_escalation": detect_model_escalation(evs, agent_model, cfg),
        "retry_storm": detect_retry_storm(evs, cfg),
    }
    # Confidence grows with the amount of evidence (recent sample and baseline depth).
    confidence = round(min(99.0, 40 + 35 * (1 - math.exp(-len(recent) / 10)) + 25 * (1 - math.exp(-len(baseline) / 20))), 1)
    return {
        "attack_detected": any(d["detected"] for d in detectors.values()),
        "detectors": detectors,
        "confidence": confidence,
        "recent_events": len(recent),
        "baseline_events": len(baseline),
    }


def get_recent_events(agent_id: str, limit: int = 50):
    return fetch_agent_events(agent_id, limit=limit)


def analyze_agent(agent_id: str, agent_model: Optional[str] = None) -> dict:
    events = fetch_agent_events(agent_id, limit=500)
    return {"agent_id": agent_id, **run_detectors(events, agent_model)}
