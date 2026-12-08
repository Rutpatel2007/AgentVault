# Gemini

**Status: live-validated on `gemini-3.5-flash-lite`.** On 2026-12-08 the [live validation harness](live-validation.md)
ran every tier against Gemini (13 provider requests, $0.000488 at paid-tier prices, on a free-tier key): all 7 safe
checks passed (including streaming), the stress check let exactly two of four concurrent requests through a budget
that fits two, and 11 of 11 charges and usages re-computed exactly. Reasoning findings:

| Check | Result |
| --- | --- |
| `max_tokens=64`, no effort | 0 hidden reasoning tokens (model thinks minimally by default) |
| `reasoning_effort=low` | 57 hidden tokens, within the documented 1,024 |
| `reasoning_effort=none` | 57 hidden tokens: reasoning is **not** switched off on 3.x, as Google documents |

Charges were not matched against an invoice: the key is on the free tier, so Google billed $0. Other models and the
behaviours below that the harness does not exercise are tested against the built-in mock provider only.

**New keys:** Google returned 404 for `gemini-2.5-flash-lite` on chat completions for a key created in December 2026,
although the model is listed. Use `--model gemini-3.5-flash-lite --max-usd 0.20`: newer models have no documented
thinking maximum, so the harness reserves 65,536 hidden reasoning tokens ($0.16) as residual exposure.

## How the gateway talks to Gemini

- Endpoint: Gemini's OpenAI-compatible API, `https://generativelanguage.googleapis.com/v1beta/openai`
  (`DOW_UPSTREAM_BASE_URL`). Only `POST /chat/completions` is forwarded (streaming and non-streaming).
- Credential: `GEMINI_API_KEY` (or `GEMINI_API_KEY_FILE`), sent only to that host, never logged.
- Default model for examples and the harness: `gemini-2.5-flash-lite` (`GEMINI_MODEL`), the cheapest priced model.
  Keys created recently may not be able to call it; `gemini-3.5-flash-lite` is priced and validated live.
- Error bodies: Gemini's OpenAI-compatible layer wraps errors in a list (`[{"error": {...}}]`); the gateway relays them
  unchanged with the provider's status.
- Usage: read from the response's `usage` (and the final stream chunk with `stream_options.include_usage`, which the
  gateway adds). Billable output is `max(completion_tokens, total_tokens - prompt_tokens)` because Gemini's
  OpenAI-compatible layer leaves hidden reasoning tokens out of `completion_tokens`.
- Reasoning: with a project `reasoning_effort`, the gateway forwards that effort and reserves Google's documented
  thinking budget for it (2.5 models: low 1,024, medium 8,192, high 24,576 tokens). Without one, requests to models
  that think by default carry a `reasoning_not_reserved` warning. 2.5 Pro and 3.x models cannot switch reasoning off
  (`none` is raised to `low`); for 3.x no numeric budget is documented, so set `reasoning_reserve_tokens`.
- Errors: a provider 4xx or 5xx (including Gemini's own 429 rate limit) is relayed to the client with its status and
  the reservation is released, on the assumption that a failed request is not billed (one of the open questions).
- Timeouts: `DOW_UPSTREAM_TIMEOUT_S` (default 120 s) for the response; 10 s to connect. A timeout after the request was
  sent returns 502 and charges the full reservation, because the provider may still bill it.
- Retries: the gateway never retries a provider call (a retry could be billed twice) and the SDK's OpenAI client uses
  `max_retries=0`. Retrying is the application's decision; `dow.call(..., retry_rate_limited=True)` retries only the
  gateway's own THROTTLE.
- Response correlation: the provider's response id and served model are stored on each request and in the evidence.
- Prices: checked against https://ai.google.dev/gemini-api/docs/pricing on 2026-11-30 (paid tier, standard, text);
  `gemini-3.5-flash-lite`, `gemini-3.6-flash` and `gemini-3.8-flash` added from https://aistudio.google.com/docs/pricing
  on 2026-12-08. Google doubles 3.6 and 3.8 Flash prices on 2027-01-01; the table's `price_changes` applies that on
  the day.
  Override with `DOW_PRICING_FILE`. The gateway cannot see Google's free-tier quotas or billing.

## What the provider side needs

A Gemini API key from Google AI Studio on a project with billing enabled (or the free tier, within its quotas). No other
provider configuration is needed. Google's own spend caps and budget alerts in Cloud Billing are a useful second line;
they are not a substitute, because billing alerts arrive after the money is spent.

## Open questions only a live run can answer

- Whether `max_tokens` bounds hidden reasoning on the OpenAI-compatible endpoint, and whether `reasoning_effort` holds
  reasoning within the documented budget. If the provider exceeds the reservation, the overage is billed and recorded
  and later requests are stopped, but that one request is not.
- Whether usage is always present on the final stream chunk.
- Whether a failed request (4xx/5xx) is ever billed. The gateway releases the reservation on the assumption that it is
  not.
- The served model name and response id format the provider returns.

## Known limits

- One upstream protocol (OpenAI-compatible). No native Gemini or Anthropic adapter.
- Input tokens are estimated without Gemini's tokenizer (rounded up); provider usage is authoritative at settlement.
- Context caching, grounding with Google Search, audio, files and other parameters whose cost the gateway cannot bound
  are refused (`unsupported_parameter`, `unpriced_tool`, `unpriced_content`), not forwarded.
