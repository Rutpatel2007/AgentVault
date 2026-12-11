"""Cost and token metering for gateway requests.

Prices come from the shared twin_engine pricing table (ProviderPricingConfig.LLM_PRICING, USD per
1M tokens, overridable with DOW_PRICING_FILE). Unknown models are refused: real traffic must
never be priced by guesswork.

Input tokens are estimated before the call (no tokenizer dependency) and deliberately rounded
up, so a reservation over-estimates rather than under-estimates. After the call the provider's
reported usage replaces the estimate."""
import json
import math
from typing import Any, Dict, Optional

import app.core.engine_path  # noqa: F401  (puts twin_engine on sys.path)
from providers.pricing import ProviderPricingConfig

MICROS_PER_USD = 1_000_000
CHARS_PER_TOKEN = 3.0  # conservative: real tokenizers average ~4 chars/token for English
PER_MESSAGE_OVERHEAD = 4
IMAGE_TOKENS = 1500  # flat, conservative charge per image part


class UnpricedModel(ValueError):
    pass


def model_prices(model: str, on: Optional[str] = None) -> Dict[str, float]:
    """Rates in force for a model on a UTC date (default today), honouring announced price_changes."""
    pricing = ProviderPricingConfig.effective_pricing(model, on)
    if not pricing:
        raise UnpricedModel(
            f"Model '{model}' has no configured price. Add it to the pricing table "
            f"(DOW_PRICING_FILE) before routing traffic to it."
        )
    return pricing


def _rates(model: str, input_tokens: int):
    """(input, output) USD per 1M tokens for this prompt size, honouring long-context tiers."""
    p = model_prices(model)
    threshold = p.get("long_context_threshold")
    if threshold and input_tokens > threshold:
        return p.get("input_per_1m_long", p["input_per_1m"]), p.get("output_per_1m_long", p["output_per_1m"])
    return p["input_per_1m"], p["output_per_1m"]


def cost_micros(model: str, input_tokens: int, output_tokens: int) -> int:
    """Exact cost in micro-USD, rounded up. $X per 1M tokens == X micro-USD per token."""
    rin, rout = _rates(model, input_tokens)
    return int(math.ceil(input_tokens * rin + output_tokens * rout))


def max_output_tokens_for(model: str, input_tokens: int, budget_micros: int) -> int:
    """Largest output token count whose worst-case cost fits in budget_micros."""
    rin, rout = _rates(model, input_tokens)
    remaining = budget_micros - input_tokens * rin
    if remaining <= 0:
        return 0
    if rout <= 0:
        return 10**9
    return int(math.floor(remaining / rout))


def tokens_from_text(text: str) -> int:
    return int(math.ceil(len(text) / CHARS_PER_TOKEN)) if text else 0


def _content_tokens(content: Any) -> int:
    if content is None:
        return 0
    if isinstance(content, str):
        return tokens_from_text(content)
    if isinstance(content, list):
        total = 0
        for part in content:
            if isinstance(part, dict):
                if part.get("type") in ("image_url", "input_image", "image"):
                    total += IMAGE_TOKENS
                elif "text" in part:
                    total += tokens_from_text(str(part.get("text") or ""))
                else:
                    total += tokens_from_text(json.dumps(part))
            else:
                total += tokens_from_text(str(part))
        return total
    return tokens_from_text(json.dumps(content))


def estimate_input_tokens(body: Dict[str, Any]) -> int:
    total = 3
    for msg in body.get("messages") or []:
        if not isinstance(msg, dict):
            total += tokens_from_text(str(msg))
            continue
        total += PER_MESSAGE_OVERHEAD
        total += _content_tokens(msg.get("content"))
        if msg.get("tool_calls"):
            total += tokens_from_text(json.dumps(msg["tool_calls"]))
        if msg.get("name"):
            total += tokens_from_text(str(msg["name"]))
    for key in ("tools", "functions", "response_format"):
        if body.get(key):
            total += tokens_from_text(json.dumps(body[key]))
    return total


def requested_output_cap(body: Dict[str, Any]) -> Optional[int]:
    for key in ("max_completion_tokens", "max_tokens"):
        val = body.get(key)
        if val is not None:
            return int(val)
    return None


def usd(micros: Optional[int]) -> float:
    return round((micros or 0) / MICROS_PER_USD, 6)


def micros(usd_amount: Optional[float]) -> Optional[int]:
    if usd_amount is None:
        return None
    if not math.isfinite(usd_amount) or usd_amount < 0:
        raise ValueError("USD amounts must be finite and non-negative")
    return int(round(usd_amount * MICROS_PER_USD))


PRICE_SOURCE_DATE = "2026-11-30"  # date the default table was checked against the provider's price page


def pricing_version() -> str:
    """Short content hash of the whole price table in force. Any change to any price (including a
    DOW_PRICING_FILE override) changes it, so each logged charge names the exact prices used."""
    import hashlib
    blob = json.dumps(ProviderPricingConfig.LLM_PRICING, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def pricing_info(model: str, input_tokens: int) -> Dict[str, Any]:
    """The rates applied to one request, stored with it so its charge can be recomputed later."""
    p = model_prices(model)
    rin, rout = _rates(model, input_tokens)
    long_tier = bool(p.get("long_context_threshold") and input_tokens > p["long_context_threshold"])
    return {"version": pricing_version(), "checked": PRICE_SOURCE_DATE, "model": model,
            "tier": "long_context" if long_tier else "standard", "input_per_1m": rin, "output_per_1m": rout}
