import json
import logging
import os
from typing import Any, Optional

from dotenv import load_dotenv
from pydantic import BaseModel, Field, ValidationError

if os.getenv("DOW_DOTENV", "1") != "0":  # DOW_DOTENV=0: ignore any .env file (tests, CI)
    load_dotenv()
logger = logging.getLogger("ai_analyzer")
try:
    from google import genai
    from google.genai import types
    HAS_GENAI = True
except ImportError:
    HAS_GENAI = False

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
client = None

if HAS_GENAI and GEMINI_API_KEY:
    try:
        client = genai.Client(
            api_key=GEMINI_API_KEY,
            http_options=types.HttpOptions(timeout=30000),
        )
    except Exception:
        client = None

MODEL = os.getenv("DOW_ANALYZER_MODEL", "gemini-2.5-flash")


# --------------------------------------------------
# AI response schema
# --------------------------------------------------

class SecurityAnalysis(BaseModel):
    attack_detected: bool
    risk_score: float = Field(ge=0, le=100)
    confidence: float = Field(ge=0, le=100)
    attack_type: str
    reasoning: str
    economic_threat: str
    recommended_action: str


# --------------------------------------------------
# Gemini security analysis
# --------------------------------------------------

ACTION_MAP = {"ALLOW": "ALLOW", "WARN": "WARN", "THROTTLE": "THROTTLE", "RESTRICT": "RESTRICT", "BLOCK": "BLOCK"}

DETECTOR_TO_ATTACK_TYPE = {
    "request_flood": "request_flood",
    "token_explosion": "token_explosion",
    "cost_acceleration": "cost_acceleration",
    "tool_abuse": "tool_abuse",
    "model_escalation": "runaway_agent",
    "retry_storm": "runaway_agent",
}


def deterministic_analysis(risk: dict[str, Any], decision: dict[str, Any]) -> SecurityAnalysis:
    """Analysis built purely from the backend's detectors, risk engine and policy engine.
    Used when no Gemini client is configured or the model's answer is unusable."""
    factors = risk.get("risk_factors", {})
    detector_scores = {k: v for k, v in factors.items() if k in DETECTOR_TO_ATTACK_TYPE}
    fired = [k for k, v in detector_scores.items() if v >= 50]
    if not fired:
        attack_type = "none"
    elif len(fired) == 1:
        attack_type = DETECTOR_TO_ATTACK_TYPE[fired[0]]
    else:
        attack_type = "mixed"
    metrics = risk.get("economic_metrics", {})
    reasons = decision.get("triggered_detectors") or ["No detector exceeded its baseline threshold."]
    tte = metrics.get("time_to_exhaustion_minutes")
    return SecurityAnalysis(
        attack_detected=bool(fired),
        risk_score=float(risk.get("risk_score", 0.0)),
        confidence=float(risk.get("detection_confidence", 0.0)),
        attack_type=attack_type,
        reasoning="Deterministic analysis: " + " ".join(reasons),
        economic_threat=(
            f"Burn rate ${metrics.get('projected_cost_1h', 0):.4f}/h, projected ${metrics.get('projected_cost_24h', 0):.4f} over 24h; "
            + (f"budget exhausted in {tte:.0f} min at this rate." if tte is not None else "no active spend.")
        ),
        recommended_action=ACTION_MAP.get(decision.get("action", "ALLOW"), "WARN"),
    )


def analyze_with_ai(
    telemetry: dict[str, Any],
    economic_metrics: dict[str, Any],
    fallback: Optional[SecurityAnalysis] = None,
) -> SecurityAnalysis:

    prompt = f"""
You are the AI security analyst for Denial of Wallet.

Denial of Wallet is an economic security system that protects
autonomous AI agents from runaway, adversarial, or financially
destructive AI usage.

Analyze the supplied telemetry and economic metrics.

Look for:

1. Request flooding
2. Token amplification or token explosions
3. Abnormally expensive requests
4. Cost acceleration
5. Excessive tool usage
6. Runaway autonomous behavior
7. Repeated suspicious patterns
8. Other behavior that could cause denial of wallet

IMPORTANT RULES:

- Analyze behavior, not just raw thresholds.
- Distinguish legitimate high usage from suspicious behavior.
- Do not invent telemetry values.
- Do not invent financial values.
- The supplied economic metrics are calculated by the backend
  and must be treated as the financial source of truth.
- Risk score must be between 0 and 100.
- Confidence must be between 0 and 100.
- Recommended action must be one of:
  ALLOW, WARN, THROTTLE, RESTRICT, BLOCK.

Allowed attack types:

- none
- request_flood
- token_explosion
- cost_acceleration
- tool_abuse
- runaway_agent
- mixed

Return ONLY valid JSON.

Required JSON structure:

{{
    "attack_detected": true,
    "risk_score": 0,
    "confidence": 0,
    "attack_type": "none",
    "reasoning": "Explain why the behavior is or is not suspicious.",
    "economic_threat": "Explain the economic threat using only supplied metrics.",
    "recommended_action": "ALLOW"
}}

ECONOMIC METRICS:

{json.dumps(economic_metrics, indent=2, default=str)}

TELEMETRY:

{json.dumps(telemetry, indent=2, default=str)}
"""

    if client is None:
        if fallback is None:
            raise RuntimeError("Gemini client not configured and no deterministic fallback supplied")
        return fallback

    try:
        response = client.models.generate_content(
            model=MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.1,
            ),
        )
        result = SecurityAnalysis(**json.loads(response.text))
        if result.recommended_action not in ACTION_MAP:
            raise ValueError(f"Unexpected action {result.recommended_action}")
        return result
    except (ValueError, ValidationError, json.JSONDecodeError) as exc:
        logger.warning("Gemini analysis unusable (%s); using deterministic analysis", exc)
    except Exception as exc:
        logger.warning("Gemini call failed (%s); using deterministic analysis", exc)
    if fallback is None:
        raise RuntimeError("Gemini analysis failed and no deterministic fallback supplied")
    return fallback
