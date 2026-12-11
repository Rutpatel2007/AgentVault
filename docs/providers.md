# LLM providers

The gateway speaks the OpenAI chat completions protocol to its upstream. Besides Gemini, any provider with an
OpenAI-compatible endpoint works, and several can be used at once: each request goes to the provider that serves its
model.

## Turning providers on

```
DOW_PROVIDERS=openai,anthropic        # a comma-separated list of the presets below
OPENAI_API_KEY=...                    # or DOW_OPENAI_API_KEY, or DOW_OPENAI_API_KEY_FILE
ANTHROPIC_API_KEY=...
```

- Each listed provider gets its own client with its own key. A key is read from `DOW_<ID>_API_KEY` (or its `_FILE`
  variant), else from the provider's usual variable. Keys are never logged; `/health/ready` only says
  `provider:<id>: configured` or `no key`.
- The provider's catalog prices (below) are added to the price table at startup. A model in `DOW_PRICING_FILE` keeps
  the file's price: an operator's pricing file always wins.
- A request is routed by its `model`: `gpt-5-nano` to OpenAI, `claude-haiku-5-5` to Anthropic, and so on. Models that
  no enabled provider serves (the built-in Gemini models, unless `gemini` is listed) go to the single default upstream
  (`DOW_UPSTREAM_BASE_URL`), exactly as without `DOW_PROVIDERS`.
- A project picks its providers through `allowed_models`. A budget downgrade (`downgrade_models`) never crosses
  providers: the replacement would go to another company under another key and data agreement.
- An enabled provider without a key is a startup warning; its models get `503 upstream_not_configured`. An unknown
  provider id, or a paid provider's host over plain http, is a startup error.
- `DOW_<ID>_BASE_URL` overrides a preset's URL (a regional endpoint, or a company proxy). Traffic is labelled `live`
  only on a preset's own https host; anything else is `unverified`.

Without `DOW_PROVIDERS`, nothing changes: one upstream, `DOW_UPSTREAM_BASE_URL` with `DOW_UPSTREAM_API_KEY` or
`GEMINI_API_KEY`.

## Presets and catalog prices

USD per 1M tokens, standard tier, text. Checked on 2026-12-11 against each provider's own pricing page. Only models
whose API id and price were both confirmed there are listed.

| Provider (`id`) | Base URL | Key variable | Catalog models (input / output) |
|---|---|---|---|
| Google Gemini (`gemini`) | `https://generativelanguage.googleapis.com/v1beta/openai` | `GEMINI_API_KEY` | Built-in Gemini table ([gemini.md](gemini.md)) |
| OpenAI (`openai`) | `https://api.openai.com/v1` | `OPENAI_API_KEY` | `gpt-5-nano` 0.05 / 0.40, `gpt-6-luna` 0.10 / 0.50, `gpt-4o-mini` 0.15 / 0.60, `gpt-5.6-luna` 0.20 / 1.20, `gpt-5-mini` 0.25 / 2.00, `gpt-4.1-mini` 0.40 / 1.60, `gpt-6.1-terra` 1.00 / 5.00, `gpt-6.2-sol` 2.00 / 10.00 |
| Anthropic (`anthropic`) | `https://api.anthropic.com/v1` | `ANTHROPIC_API_KEY` | `claude-haiku-5-5` 0.10 / 0.50, `claude-sonnet-5-5` 2 / 10, `claude-opus-5-5` 4 / 20, `claude-fable-5-2` 8 / 40 |
| Groq (`groq`) | `https://api.groq.com/openai/v1` | `GROQ_API_KEY` | `openai/gpt-oss-20b` 0.17 / 0.36, `openai/gpt-oss-120b` 0.33 / 0.71 |
| DeepSeek (`deepseek`) | `https://api.deepseek.com` | `DEEPSEEK_API_KEY` | `deepseek-flash` 0.30 / 1.20, `deepseek-v4-pro` 1.32 / 3.96 (peak rates) |
| Mistral AI (`mistral`) | `https://api.mistral.ai/v1` | `MISTRAL_API_KEY` | `ministral-8b-2512` 0.15 / 0.15, `mistral-small-2603` 0.15 / 0.60, `mistral-large-4-0` 0.70 / 2.10 |
| xAI (`xai`) | `https://api.x.ai/v1` | `XAI_API_KEY` | `grok-4.7` 2 / 6 |
| OpenRouter (`openrouter`) | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` | none: add yours (below) |
| Together AI (`together`) | `https://api.together.xyz/v1` | `TOGETHER_API_KEY` | none: add yours (below) |
| Ollama, local (`ollama`) | `http://localhost:11434/v1` | none | none: add yours (below) |

Long prompts: OpenAI's `gpt-6.2-sol`, `gpt-6.1-terra`, `gpt-6-luna` and `gpt-5.6-luna` charge higher rates above
272K input tokens, and `claude-haiku-5-5` above 100K; both tiers are in the table and applied per request.

Sources: [OpenAI](https://developers.openai.com/api/docs/pricing),
[Anthropic](https://platform.claude.com/docs/en/about-claude/pricing),
[Groq](https://console.groq.com/docs/models), [DeepSeek](https://api-docs.deepseek.com/quick_start/pricing),
[Mistral](https://docs.mistral.ai/inference/pricing) (model pages give the API ids),
[xAI](https://docs.x.ai/developers/models).

## Adding a model or a provider's prices

Put the model in a JSON file, name it in `DOW_PRICING_FILE`, and say which provider serves it:

```json
{
  "llm_pricing": {
    "anthropic/claude-sonnet-5-5": {"input_per_1m": 2.0, "output_per_1m": 10.0, "provider": "openrouter"},
    "llama3.3": {"input_per_1m": 0, "output_per_1m": 0, "provider": "ollama"}
  }
}
```

Use the provider's published price for the exact model id you send. A model with no price is refused
(`400 model_not_priced`); the gateway never guesses a price.

## What differs between providers

| Provider | Output cap and hidden reasoning | Notes |
|---|---|---|
| OpenAI | The gateway always sends `max_completion_tokens` (its reasoning models refuse `max_tokens`). Reasoning tokens are billed as output and count inside that cap, so the reservation bounds them. | |
| Anthropic | Through Anthropic's [OpenAI SDK compatibility](https://platform.claude.com/docs/en/api/openai-sdk) layer. Thinking is on by default on Claude 5 models, is not returned, and must fit under `max_tokens`. | `reasoning_effort` is ignored; `n` must be 1; `response_format` only takes `json_schema` with `strict: true` (others get 400, which the gateway passes on and does not charge). Prompt caching details are not reported there. |
| DeepSeek | Not documented on the pricing page. | Prices drop by half off-peak; the table uses peak rates, so the ledger can record up to twice the off-peak invoice. Never under. |
| xAI | Reasons at `high` effort by default; xAI does not document whether `max_tokens` bounds reasoning. | |
| Groq, Mistral, OpenRouter, Together, Ollama | Standard OpenAI-compatible behaviour. | |

Wherever a provider bills more than a reservation, the gateway records the overage from the provider's own usage and
stops later requests of that budget. Run `tools/provider_check.py` (below) before relying on a provider: it measures
these behaviours with your key.

## Testing a provider with your key

`tools/provider_check.py` starts the gateway on 127.0.0.1 with a throwaway ledger and `DOW_PROVIDERS=<id>`, then:

1. `models`: `GET /models` at the provider (free). A rejected key stops here.
2. `basic`: one request. It must settle from the provider's own usage, the charge must re-compute exactly from the
   price table, and stay within the reservation.
3. `streaming`: one streamed request. It must end normally and settle from usage on the last chunk.
4. `budget`: a project with a $0.000001 budget is refused with 402 before anything is sent (free).
5. `unpriced`: an unknown model is refused with 400 before anything is sent (free).

It spends at most `--max-usd` (default $0.05; two requests on the cheapest models cost about $0.0001), asks before
sending anything paid, and writes `tools/live_results/<time>_provider_<id>/results.json` without prompts, completions
or keys.

On Windows (asks for the key with hidden typing):

```
powershell -ExecutionPolicy Bypass -File backend\tools\test_provider.ps1 -List
powershell -ExecutionPolicy Bypass -File backend\tools\test_provider.ps1 -Provider openai
powershell -ExecutionPolicy Bypass -File backend\tools\test_provider.ps1 -Provider anthropic -Model claude-sonnet-5-5
```

Anywhere else: `cd backend && OPENAI_API_KEY=... python -m tools.provider_check --provider openai`. Add `--mock` to
run the same checks free against the built-in mock provider.

To use providers from the console and your own agents, start the gateway with them:

```
powershell -ExecutionPolicy Bypass -File backend\tools\start_gateway_providers.ps1 -Providers openai,anthropic
```
