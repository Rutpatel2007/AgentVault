# app/utils/pricing.py
"""
Backend pricing. Uses the same ProviderPricingConfig as the Digital Twin engine so the
firewall, the planner and the telemetry API never disagree about what something costs.
"""
from typing import Any, Optional

import app.core.engine_path  # noqa: F401  (puts the engine on sys.path)
from providers.pricing import ProviderPricingConfig

LLM_PROVIDERS = {"gemini", "google", "openai", "anthropic", "llm"}


def is_known_model(model: Optional[str]) -> bool:
    return ProviderPricingConfig.is_known_model(model)


def get_model_pricing(model: str) -> dict:
    """
    Pricing for a model. Unknown models are priced at the most expensive known model:
    for a security control, under-estimating spend is the unsafe direction.
    """
    pricing = ProviderPricingConfig.LLM_PRICING.get((model or "").strip())
    return dict(pricing) if pricing else dict(ProviderPricingConfig.most_expensive_pricing())


def calculate_token_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    """Calculate LLM cost from input/output token usage."""
    if input_tokens < 0 or output_tokens < 0:
        raise ValueError("Token counts cannot be negative")
    pricing = get_model_pricing(model)
    cost = (input_tokens / 1_000_000) * pricing["input_per_1m"] + (output_tokens / 1_000_000) * pricing["output_per_1m"]
    return round(cost, 6)


def calculate_event_cost(
    model: Optional[str],
    input_tokens: int = 0,
    output_tokens: int = 0,
    provider: Optional[str] = None,
    operation: Optional[str] = None,
    units: int = 0,
) -> float:
    """Cost of one usage event: token cost for LLM calls, unit cost for priced tools."""
    provider_clean = (provider or "").lower().strip()
    cost = 0.0
    if input_tokens or output_tokens or provider_clean in LLM_PROVIDERS or (not provider_clean and model):
        cost += calculate_token_cost(model or "", input_tokens, output_tokens)
    if provider_clean and provider_clean not in LLM_PROVIDERS and units:
        cost += ProviderPricingConfig.calculate_tool_cost(provider_clean, operation or "", units)
    return round(cost, 6)


def model_price_per_token(model: Optional[str]) -> float:
    return ProviderPricingConfig.blended_price_per_token(model)


def cheaper_models(model: Optional[str]) -> list[str]:
    current = model_price_per_token(model)
    return [m for m in ProviderPricingConfig.models_by_price() if model_price_per_token(m) < current]


def event_cost(event: dict[str, Any]) -> float:
    """Authoritative cost of a stored event: actual cost if reported, otherwise estimate."""
    meta = event.get("metadata") or {}
    for value in (event.get("actual_cost"), meta.get("actual_cost"), event.get("estimated_cost")):
        if value is not None:
            try:
                return float(value)
            except (TypeError, ValueError):
                continue
    return 0.0
