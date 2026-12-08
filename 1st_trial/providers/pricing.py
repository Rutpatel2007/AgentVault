from typing import Dict, Any, List, Optional
import json
import logging
import os
from decimal import Decimal, ROUND_HALF_UP

logger = logging.getLogger("dow.pricing")


class ProviderPricingConfig:
    """
    Configuration-driven pricing repository for external AI providers & tools.
    Zero real API calls are executed by this simulation engine.

    The tables below are defaults. Set DOW_PRICING_FILE to a JSON file with any of
    the keys "llm_pricing", "tool_pricing" or "model_profiles" to override or extend
    them without touching code (e.g. when a provider changes its price list).
    """

    # LLM Provider Pricing (USD per 1,000,000 tokens), Gemini Developer API paid tier, standard,
    # text. Verified 2026-11-30 against https://ai.google.dev/gemini-api/docs/pricing .
    # Output prices include thinking tokens. Models priced in tiers by prompt size carry
    # long_context_threshold plus *_long rates, used when a prompt exceeds the threshold.
    LLM_PRICING: Dict[str, Dict[str, float]] = {
        "gemini-2.5-flash-lite": {
            "input_per_1m": 0.10,
            "output_per_1m": 0.40
        },
        "gemini-2.5-flash": {
            "input_per_1m": 0.30,
            "output_per_1m": 2.50
        },
        "gemini-2.5-pro": {
            "input_per_1m": 1.25, "output_per_1m": 10.00,
            "long_context_threshold": 200_000, "input_per_1m_long": 2.50, "output_per_1m_long": 15.00,
        },
        "gemini-3.1-pro-preview": {
            "input_per_1m": 2.00, "output_per_1m": 12.00,
            "long_context_threshold": 200_000, "input_per_1m_long": 4.00, "output_per_1m_long": 18.00,
        },
        # Verified 2026-12-08 against https://aistudio.google.com/docs/pricing (Standard, text).
        "gemini-3.5-flash-lite": {
            "input_per_1m": 0.30,
            "output_per_1m": 2.50
        },
        # Verified 2026-12-08 against https://aistudio.google.com/docs/pricing (Standard, text). Google doubles
        # both Flash prices on 2027-01-01; the gateway applies price_changes from that date.
        "gemini-3.6-flash": {
            "input_per_1m": 0.75, "output_per_1m": 3.75,
            "price_changes": [{"from": "2027-01-01", "input_per_1m": 1.50, "output_per_1m": 7.50}],
        },
        "gemini-3.8-flash": {
            "input_per_1m": 0.75, "output_per_1m": 3.75,
            "price_changes": [{"from": "2027-01-01", "input_per_1m": 1.50, "output_per_1m": 7.50}],
        },
        # Planning alias used by the Digital Twin simulator; priced as gemini-3.1-pro-preview.
        "gemini-3.1-pro": {
            "input_per_1m": 2.00, "output_per_1m": 12.00,
            "long_context_threshold": 200_000, "input_per_1m_long": 4.00, "output_per_1m_long": 18.00,
        },
    }

    # Search & Tool Provider Pricing (USD per call)
    TOOL_PRICING: Dict[str, Dict[str, float]] = {
        "serpapi": {
            "search_per_call": 0.01 # $0.01 per search
        },
        "elevenlabs": {
            "tts_per_1k_chars": 0.03 # $0.03 per 1,000 voice characters
        },
        "code_sandbox": {
            "execution_per_call": 0.005 # $0.005 per sandbox execution
        }
    }

    # Per-model planning attributes.
    #   capability: relative task-quality ceiling of the model (0..1). The planner and
    #               resimulator derive quality scores from it instead of fixed numbers.
    #   display_name: human label used in strategy names.
    MODEL_PROFILES: Dict[str, Dict[str, Any]] = {
        "gemini-2.5-flash-lite": {"capability": 0.78, "display_name": "Flash Lite"},
        "gemini-2.5-flash": {"capability": 0.90, "display_name": "Flash"},
        "gemini-2.5-pro": {"capability": 0.95, "display_name": "2.5 Pro"},
        "gemini-3.5-flash-lite": {"capability": 0.85, "display_name": "3.5 Flash Lite"},
        "gemini-3.6-flash": {"capability": 0.92, "display_name": "3.6 Flash"},
        "gemini-3.8-flash": {"capability": 0.94, "display_name": "3.8 Flash"},
        "gemini-3.1-pro-preview": {"capability": 0.97, "display_name": "Pro"},
        "gemini-3.1-pro": {"capability": 0.97, "display_name": "Pro"},
    }

    DEFAULT_CAPABILITY = 0.75

    @classmethod
    def load_overrides(cls, path: Optional[str] = None) -> bool:
        path = path or os.getenv("DOW_PRICING_FILE")
        if not path:
            return False
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as exc:
            logger.warning("Could not load pricing overrides from %s: %s", path, exc)
            return False
        cls.LLM_PRICING.update(data.get("llm_pricing", {}))
        cls.TOOL_PRICING.update(data.get("tool_pricing", {}))
        cls.MODEL_PROFILES.update(data.get("model_profiles", {}))
        return True

    # ------------------------------------------------------------------
    # Model metadata helpers
    # ------------------------------------------------------------------
    @classmethod
    def is_known_model(cls, model: Optional[str]) -> bool:
        return (model or "").strip() in cls.LLM_PRICING

    @classmethod
    def model_capability(cls, model: Optional[str]) -> float:
        profile = cls.MODEL_PROFILES.get((model or "").strip())
        return float(profile["capability"]) if profile else cls.DEFAULT_CAPABILITY

    @classmethod
    def model_display_name(cls, model: Optional[str]) -> str:
        profile = cls.MODEL_PROFILES.get((model or "").strip())
        return profile["display_name"] if profile else (model or "unknown")

    @classmethod
    def effective_pricing(cls, model: Optional[str], on: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Rates in force for a model on a UTC date (YYYY-MM-DD, default today), or None if unpriced.
        An entry may carry "price_changes": [{"from": "YYYY-MM-DD", <rate keys>...}], applied from that
        date on, so a price change the provider has announced takes effect on its day without a release."""
        pricing = cls.LLM_PRICING.get((model or "").strip())
        if not pricing:
            return None
        changes = pricing.get("price_changes")
        if not changes:
            return pricing
        if on is None:
            from datetime import datetime, timezone
            on = datetime.now(timezone.utc).date().isoformat()
        rates = {k: v for k, v in pricing.items() if k != "price_changes"}
        for change in sorted(changes, key=lambda c: c["from"]):
            if change["from"] <= on:
                rates.update({k: v for k, v in change.items() if k != "from"})
        return rates

    @classmethod
    def most_expensive_pricing(cls) -> Dict[str, float]:
        current = [cls.effective_pricing(m) or {} for m in cls.LLM_PRICING]
        return max(current, key=lambda p: p["input_per_1m"] + p["output_per_1m"])

    @classmethod
    def blended_price_per_token(cls, model: Optional[str], output_share: float = 0.2) -> float:
        """USD per token for a given input/output token mix. Unknown models are priced
        at the most expensive known rate so estimates never under-count."""
        pricing = cls.effective_pricing(model) or cls.most_expensive_pricing()
        output_share = max(0.0, min(1.0, output_share))
        return ((1 - output_share) * pricing["input_per_1m"] + output_share * pricing["output_per_1m"]) / 1_000_000.0

    @classmethod
    def max_blended_price_per_token(cls, output_share: float = 0.2) -> float:
        return max(cls.blended_price_per_token(m, output_share) for m in cls.LLM_PRICING)

    @classmethod
    def models_by_price(cls, allowed: Optional[List[str]] = None) -> List[str]:
        models = [m for m in cls.LLM_PRICING if not allowed or m in allowed]
        return sorted(models, key=lambda m: cls.blended_price_per_token(m))

    @classmethod
    def cheapest_model(cls, allowed: Optional[List[str]] = None) -> Optional[str]:
        ordered = cls.models_by_price(allowed)
        return ordered[0] if ordered else None

    # ------------------------------------------------------------------
    # Cost calculation
    # ------------------------------------------------------------------
    @classmethod
    def calculate_llm_cost(cls, model: str, input_tokens: int, output_tokens: int, strict: bool = False) -> float:
        if input_tokens < 0 or output_tokens < 0:
            raise ValueError(f"Token counts cannot be negative: input_tokens={input_tokens}, output_tokens={output_tokens}")

        model_clean = (model or "").strip()
        if strict and model_clean not in cls.LLM_PRICING:
            raise ValueError(f"Unknown LLM model '{model}' is not permitted by pricing configuration")

        if not model_clean:
            model_clean = "gemini-2.5-flash"

        pricing = cls.effective_pricing(model_clean) or cls.LLM_PRICING["gemini-2.5-flash"]
        rin, rout = pricing["input_per_1m"], pricing["output_per_1m"]
        threshold = pricing.get("long_context_threshold")
        if threshold and input_tokens > threshold:
            rin = pricing.get("input_per_1m_long", rin)
            rout = pricing.get("output_per_1m_long", rout)
        input_cost = (input_tokens / 1_000_000.0) * rin
        output_cost = (output_tokens / 1_000_000.0) * rout
        return round(input_cost + output_cost, 6)

    @classmethod
    def calculate_tool_cost(cls, provider: str, operation: str, units: int = 1, strict: bool = False) -> float:
        if units < 0:
            raise ValueError(f"Tool execution units cannot be negative: units={units}")
        provider_clean = (provider or "").lower().strip()

        if strict and provider_clean not in cls.TOOL_PRICING:
            raise ValueError(f"Unknown tool provider '{provider}' is not permitted by pricing configuration")

        if provider_clean == "serpapi":
            return round(units * cls.TOOL_PRICING["serpapi"]["search_per_call"], 6)
        elif provider_clean == "elevenlabs":
            return round((units / 1000.0) * cls.TOOL_PRICING["elevenlabs"]["tts_per_1k_chars"], 6)
        elif provider_clean == "code_sandbox":
            return round(units * cls.TOOL_PRICING["code_sandbox"]["execution_per_call"], 6)
        elif provider_clean in cls.TOOL_PRICING:
            # Providers added through overrides: the first configured rate is per unit.
            rate = next(iter(cls.TOOL_PRICING[provider_clean].values()))
            return round(units * float(rate), 6)

        if strict:
            raise ValueError(f"Unknown provider '{provider}' cannot be priced in strict mode")
        return round(units * 0.001, 6)

    @classmethod
    def calculate_llm_cost_decimal(cls, model: str, input_tokens: int, output_tokens: int, strict: bool = False) -> Decimal:
        cost_float = cls.calculate_llm_cost(model, input_tokens, output_tokens, strict=strict)
        return Decimal(str(cost_float)).quantize(Decimal('0.000001'), rounding=ROUND_HALF_UP)

    @classmethod
    def calculate_tool_cost_decimal(cls, provider: str, operation: str, units: int = 1, strict: bool = False) -> Decimal:
        cost_float = cls.calculate_tool_cost(provider, operation, units, strict=strict)
        return Decimal(str(cost_float)).quantize(Decimal('0.000001'), rounding=ROUND_HALF_UP)

    @classmethod
    def as_dict(cls) -> Dict[str, Any]:
        return {
            "llm_pricing": cls.LLM_PRICING,
            "tool_pricing": cls.TOOL_PRICING,
            "model_profiles": cls.MODEL_PROFILES,
        }


ProviderPricingConfig.load_overrides()
