# Known limitations (1.0.0-rc1)

What this release does not do, or does only partly. Read this before relying on the gateway for real spend.

## Validation

- **Live-validated on one model.** Every tier of the Gemini harness passed against the real service on 2026-12-08
  with `gemini-3.5-flash-lite` except the `reasoning_effort=none` probe, which confirmed 3.x models keep reasoning on
  (see [gemini.md](gemini.md)). Other models, and every other test, benchmark and acceptance result, use the built-in
  mock provider (`MOCK_PROVIDER`). Charges have not been matched against a Google invoice (free-tier key).
- **Benchmarks are synthetic.** Workload families are modelled on documented incident patterns, not recorded customer
  traffic. Detection rates, prevented spend and overhead are properties of these workloads on one machine.
- **Digital Twin accuracy is unknown.** On benchmark runs the twin predicts from a task label while the generator
  decides the traffic, so its prediction error there says nothing about real tasks.
- **No external security review.** The release security review ([security-review.md](security-review.md)) is internal.

## Providers and pricing

- One upstream protocol: the OpenAI-compatible chat completions endpoint, to any number of providers at once
  ([providers.md](providers.md)). Anthropic is reached through its OpenAI compatibility layer, which ignores
  `reasoning_effort` and some parameters. No native Gemini, Anthropic or embeddings adapters.
- Only Gemini is live-validated. The other presets are tested against the mock provider; run
  `tools/provider_check.py` with your key before relying on one.
- Input tokens are estimated without the provider's tokenizer (rounded up); provider usage is authoritative at
  settlement. A provider that bills more than a reservation is recorded as overage and stops later requests, but not
  that one request.
- Images are reserved at a flat, conservative 1,500 tokens each.
- Parameters, tools and content whose cost the gateway cannot bound (search grounding, audio, files, context caching,
  predicted outputs, service tiers) are refused, not forwarded.
- Tool costs incurred outside the LLM call (search APIs, TTS, your own services) are not seen.
- Prices come from a hand-maintained table (`twin_engine` `ProviderPricingConfig.LLM_PRICING`, overridable with
  `DOW_PRICING_FILE`); a provider price change needs a release or a pricing file, unless it was announced and
  entered as a dated `price_changes` entry. Unknown models are refused.

## Enforcement

- Kill switches are checked about once per second during a stream, so up to about 1 s of output after a kill is
  billed.
- Streaming cut-off works at chunk granularity: a stream that overruns is stopped after the chunk that crossed the
  limit (visible as small "spend above reservation" in the benchmark's streaming-overrun workloads).
- A project without a `twin_policy` treats the twin's thresholds as advice; only configured policies hold runs.
- Rate limits for login are per process; behind several replicas, add a limit at the reverse proxy.

## Operations and security

- No OIDC/SSO or SAML. Operators have their own accounts with TOTP second factor, roles, and optional per-project
  scope.
- The audit log is hash-chained; it resists edits by someone who lacks `DOW_AUDIT_HMAC_KEY`. Copy the chain head
  somewhere append-only if you need proof against an administrator who holds the key.
- The bootstrap admin token is a shared secret meant for first setup.
- Type checking runs without strict Optional checks (tests cover those paths).
- Several replicas share the ledger safely: `tools/load_test.py` sends 200 simultaneous requests across 4 replicas
  at a budget that fits 25, and exactly 25 are allowed with no overspend
  ([report](reports/load-test-2026-12-08.md)). All requests of one project update the same budget rows, so one
  project's throughput is bounded by Postgres row locks. The measured figure is about 75 requests/s at 32 concurrent
  requests, on a laptop running Docker Desktop. Different projects do not contend with each other.
- Gateway overhead (receive to forward) was 37 ms p50 unloaded and 123 ms p50 under that load on the same laptop. It
  is mostly Postgres round trips; measure on your own hardware with `tools/load_test.py`.
- The Security Lab is an operator console, not a multi-tenant customer portal.
- Retention covers request traces and sent notifications (`cli purge`). Request records themselves are kept, because
  they are the ledger that budgets reconcile against. They hold metadata only, never prompts or completions.
- The repository has no software license yet, so others may not use it beyond evaluation until one is published.

## Out of scope for this release

- Native provider SDK adapters, embeddings and image generation.
- Billing integration (invoices, chargeback) and multi-currency.
- Anomaly detection or ML-based classification on the enforcement path: enforcement is deterministic policy.
- Hosted or managed service operation.
