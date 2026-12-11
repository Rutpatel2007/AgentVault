"""Provider presets: one gateway, several OpenAI-compatible LLM providers at once.

Without DOW_PROVIDERS nothing here is active and the gateway behaves exactly as before: every request goes to the
single upstream (DOW_UPSTREAM_BASE_URL, key DOW_UPSTREAM_API_KEY or GEMINI_API_KEY).

With DOW_PROVIDERS=openai,anthropic,... each listed provider gets its own upstream client, from its preset base URL
(override: DOW_<ID>_BASE_URL) and its own key (DOW_<ID>_API_KEY, its *_FILE variant, or the provider's usual
variable such as OPENAI_API_KEY). Its catalog prices below are added to the price table, and each request is sent
to the provider that serves its model. Models a provider does not serve, and models only in DOW_PRICING_FILE without
a "provider" field, keep going to the single upstream.

Routing is by the model name in the request, so a project's allowed_models decides which providers it may use. A
budget downgrade never crosses providers (firewall._downgrade_ok), because the replacement request would go to a
different company under a different key.

Prices are USD per 1M tokens, standard tier, text, checked on PRICES_CHECKED against each provider's own pricing
page (`pricing_url`). Where a provider charges more for long prompts, long_context_threshold and *_long rates are
set, as for Gemini. Where a provider charges a time-of-day rate (DeepSeek), the higher (peak) rate is used, so the
ledger never under-counts; it can record up to twice the off-peak invoice. Only models whose price and API id were
both confirmed on the provider's page are listed; add others with DOW_PRICING_FILE (give them a "provider")."""
import os
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

PRICES_CHECKED = "2026-12-11"


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    base_url: str
    key_envs: Tuple[str, ...]          # conventional variables, after DOW_<ID>_API_KEY
    pricing_url: str
    docs_url: str
    billing: bool = True               # a paid provider: its traffic is labelled "live" when reached over https
    key_required: bool = True
    # Output cap parameter the provider requires. OpenAI's reasoning models refuse max_tokens and accept only
    # max_completion_tokens, which also bounds their hidden reasoning tokens.
    output_cap_param: Optional[str] = None
    # Models served by this provider without a catalog entry (the built-in Gemini prices), by name prefix.
    model_prefixes: Tuple[str, ...] = ()
    models: Optional[Dict[str, Dict[str, Any]]] = None
    notes: str = ""

    @property
    def host(self) -> str:
        return (urlparse(self.base_url).hostname or "").lower()


_OPENAI_LONG = 272_000  # "Long" rates apply above 272K input tokens

PRESETS: Dict[str, Provider] = {p.id: p for p in (
    Provider(
        "gemini", "Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai", ("GEMINI_API_KEY",),
        "https://ai.google.dev/gemini-api/docs/pricing", "https://ai.google.dev/gemini-api/docs/openai",
        model_prefixes=("gemini-",),  # prices already in the built-in table (twin_engine/providers/pricing.py)
        notes="Default provider. Hidden reasoning is handled by the Gemini-specific reasoning policy."),
    Provider(
        "openai", "OpenAI", "https://api.openai.com/v1", ("OPENAI_API_KEY",),
        "https://developers.openai.com/api/docs/pricing", "https://developers.openai.com/api/docs",
        output_cap_param="max_completion_tokens",
        models={
            "gpt-6.2-sol": {"input_per_1m": 2.00, "output_per_1m": 10.00, "long_context_threshold": _OPENAI_LONG,
                            "input_per_1m_long": 4.00, "output_per_1m_long": 15.00},
            "gpt-6.1-terra": {"input_per_1m": 1.00, "output_per_1m": 5.00, "long_context_threshold": _OPENAI_LONG,
                              "input_per_1m_long": 2.00, "output_per_1m_long": 7.50},
            "gpt-6-luna": {"input_per_1m": 0.10, "output_per_1m": 0.50, "long_context_threshold": _OPENAI_LONG,
                           "input_per_1m_long": 0.20, "output_per_1m_long": 0.75},
            "gpt-5.6-luna": {"input_per_1m": 0.20, "output_per_1m": 1.20, "long_context_threshold": _OPENAI_LONG,
                             "input_per_1m_long": 0.40, "output_per_1m_long": 1.80},
            "gpt-5-mini": {"input_per_1m": 0.25, "output_per_1m": 2.00},
            "gpt-5-nano": {"input_per_1m": 0.05, "output_per_1m": 0.40},
            "gpt-4.1-mini": {"input_per_1m": 0.40, "output_per_1m": 1.60},
            "gpt-4o-mini": {"input_per_1m": 0.15, "output_per_1m": 0.60},
        },
        notes="Reasoning tokens are billed as output and bounded by max_completion_tokens, which the gateway "
              "always sends to OpenAI."),
    Provider(
        "anthropic", "Anthropic (Claude)", "https://api.anthropic.com/v1", ("ANTHROPIC_API_KEY",),
        "https://platform.claude.com/docs/en/about-claude/pricing",
        "https://platform.claude.com/docs/en/api/openai-sdk",
        models={
            "claude-fable-5-2": {"input_per_1m": 8.00, "output_per_1m": 40.00},
            "claude-opus-5-5": {"input_per_1m": 4.00, "output_per_1m": 20.00},
            "claude-sonnet-5-5": {"input_per_1m": 2.00, "output_per_1m": 10.00},
            "claude-haiku-5-5": {"input_per_1m": 0.10, "output_per_1m": 0.50, "long_context_threshold": 100_000,
                                 "input_per_1m_long": 0.50, "output_per_1m_long": 2.50},
        },
        notes="Through Anthropic's OpenAI SDK compatibility layer. reasoning_effort is ignored there; n must be 1; "
              "response_format only accepts json_schema with strict=true. Thinking is on by default on Claude 5 "
              "models, is not returned, and must fit inside max_tokens."),
    Provider(
        "groq", "Groq", "https://api.groq.com/openai/v1", ("GROQ_API_KEY",),
        "https://console.groq.com/docs/models", "https://console.groq.com/docs/openai",
        models={
            "openai/gpt-oss-120b": {"input_per_1m": 0.33, "output_per_1m": 0.71},
            "openai/gpt-oss-20b": {"input_per_1m": 0.17, "output_per_1m": 0.36},
        },
        notes="Only models with a published per-token price are listed (Groq lists some as 'contact sales')."),
    Provider(
        "deepseek", "DeepSeek", "https://api.deepseek.com", ("DEEPSEEK_API_KEY",),
        "https://api-docs.deepseek.com/quick_start/pricing", "https://api-docs.deepseek.com/",
        models={
            "deepseek-flash": {"input_per_1m": 0.30, "output_per_1m": 1.20},
            "deepseek-v4-pro": {"input_per_1m": 1.32, "output_per_1m": 3.96},
        },
        notes="Peak (higher) rates: DeepSeek halves prices off-peak, so off-peak charges are over-recorded."),
    Provider(
        "mistral", "Mistral AI", "https://api.mistral.ai/v1", ("MISTRAL_API_KEY",),
        "https://docs.mistral.ai/inference/pricing", "https://docs.mistral.ai/",
        models={
            "mistral-small-2603": {"input_per_1m": 0.15, "output_per_1m": 0.60},
            "mistral-large-4-0": {"input_per_1m": 0.70, "output_per_1m": 2.10},
            "ministral-8b-2512": {"input_per_1m": 0.15, "output_per_1m": 0.15},
        },
        notes="Pinned model versions, not -latest aliases (an alias can move to a model with another price)."),
    Provider(
        "xai", "xAI (Grok)", "https://api.x.ai/v1", ("XAI_API_KEY",),
        "https://docs.x.ai/developers/models", "https://docs.x.ai/developers/grok-4-7",
        models={"grok-4.7": {"input_per_1m": 2.00, "output_per_1m": 6.00}},
        notes="Reasons at 'high' effort by default; xAI does not document whether max_tokens bounds reasoning. "
              "Anything billed above a reservation is recorded as overage and stops later requests."),
    Provider(
        "openrouter", "OpenRouter", "https://openrouter.ai/api/v1", ("OPENROUTER_API_KEY",),
        "https://openrouter.ai/models", "https://openrouter.ai/docs",
        notes="No built-in prices: OpenRouter prices vary by model and route. Add the models you use to "
              "DOW_PRICING_FILE with \"provider\": \"openrouter\"."),
    Provider(
        "together", "Together AI", "https://api.together.xyz/v1", ("TOGETHER_API_KEY",),
        "https://www.together.ai/pricing", "https://docs.together.ai/",
        notes="No built-in prices: add the models you use to DOW_PRICING_FILE with \"provider\": \"together\"."),
    Provider(
        "ollama", "Ollama (local)", "http://localhost:11434/v1", (), "https://ollama.com", "https://ollama.com",
        billing=False, key_required=False,
        notes="Local models, no bill: requests are labelled 'unverified'. Add each model to DOW_PRICING_FILE "
              "(a price of 0 is allowed) with \"provider\": \"ollama\"."),
)}


def _secret(name: str) -> Optional[str]:
    from app.gateway.config import _secret as secret
    return secret(name)


def env_prefix(pid: str) -> str:
    return f"DOW_{pid.upper()}"


def enabled_ids(raw: Optional[str] = None) -> List[str]:
    raw = os.getenv("DOW_PROVIDERS") if raw is None else raw
    return [p.strip().lower() for p in (raw or "").split(",") if p.strip()]


def key_for(p: Provider) -> Optional[str]:
    key = _secret(f"{env_prefix(p.id)}_API_KEY")
    for name in p.key_envs:
        key = key or _secret(name)
    if not key and not p.key_required:
        key = "no-key-needed"
    return key


def base_url_for(p: Provider) -> str:
    return (os.getenv(f"{env_prefix(p.id)}_BASE_URL") or p.base_url).rstrip("/")


def validate(errors: List[str], warnings: List[str]) -> None:
    """Startup checks for DOW_PROVIDERS, added to the settings' errors and warnings."""
    for pid in enabled_ids():
        p = PRESETS.get(pid)
        if p is None:
            errors.append(f"DOW_PROVIDERS: unknown provider {pid!r} (known: {', '.join(PRESETS)})")
            continue
        base = base_url_for(p)
        u = urlparse(base)
        if u.scheme not in ("http", "https") or not u.hostname:
            errors.append(f"{env_prefix(pid)}_BASE_URL is not an http(s) URL: {base!r}")
        elif p.billing and (u.hostname or "").lower() == p.host and u.scheme != "https":
            errors.append(f"{p.name} must be reached over https")
        if not key_for(p):
            names = " / ".join((f"{env_prefix(pid)}_API_KEY",) + p.key_envs)
            warnings.append(f"Provider {pid} is enabled but has no key ({names}): its models get 503 "
                            f"upstream_not_configured")


def live_hosts() -> Tuple[str, ...]:
    return tuple(sorted({p.host for p in PRESETS.values() if p.billing}))


# ---------------------------------------------------------------- price table and routing
_registered: Dict[str, str] = {}  # model -> provider id, for the catalog entries this process added


def register_prices(ids: Optional[List[str]] = None) -> Dict[str, str]:
    """Adds the catalog prices of the enabled providers to the price table. Entries already in the table (built-in
    or from DOW_PRICING_FILE) are kept: an operator's pricing file always wins. Idempotent."""
    from app.gateway import metering
    table = metering.ProviderPricingConfig.LLM_PRICING
    added: Dict[str, str] = {}
    for pid in ids if ids is not None else enabled_ids():
        p = PRESETS.get(pid)
        for model, rates in ((p.models or {}) if p else {}).items():
            if model not in table:
                table[model] = {**rates, "provider": pid}
                added[model] = pid
    _registered.update(added)
    return added


def unregister_prices() -> None:
    """Removes the entries register_prices added (tests)."""
    from app.gateway import metering
    for model in list(_registered):
        metering.ProviderPricingConfig.LLM_PRICING.pop(model, None)
    _registered.clear()


def provider_of(model: Optional[str]) -> Optional[str]:
    """The provider id that serves a model, or None for the single default upstream. A "provider" field on the
    model's price entry decides; otherwise a model in an enabled provider's catalog belongs to that provider."""
    from app.gateway import metering
    m = (model or "").strip()
    entry = metering.ProviderPricingConfig.LLM_PRICING.get(m) or {}
    pid = entry.get("provider") if isinstance(entry, dict) else None
    if isinstance(pid, str) and pid:
        return pid.lower()
    for pid in enabled_ids():
        p = PRESETS.get(pid)
        if p and ((p.models and m in p.models) or (p.model_prefixes and m.startswith(p.model_prefixes))):
            return pid
    return None


def routed_provider(model: Optional[str]) -> Optional[str]:
    """provider_of(model) if that provider is enabled, else None (the single default upstream)."""
    pid = provider_of(model)
    return pid if pid and pid in enabled_ids() and pid in PRESETS else None


def describe() -> List[Dict[str, Any]]:
    """Enabled providers for health and logs: id, base URL host, key configured or not. Never the key."""
    out = []
    for pid in enabled_ids():
        p = PRESETS.get(pid)
        if p:
            out.append({"id": pid, "host": urlparse(base_url_for(p)).hostname,
                        "key": "configured" if key_for(p) else "missing"})
    return out
