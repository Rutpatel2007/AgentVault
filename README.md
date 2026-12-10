# Denial of Wallet

**Spending limits for LLM agents, enforced before the request reaches the provider.**

Denial of Wallet is an OpenAI-compatible gateway. Your application keeps using the OpenAI SDK and changes only the
`base_url` and API key. For every request the gateway reserves the worst-case cost against the project, key, agent and
run budgets *before* forwarding it, settles the real cost from the provider's usage afterwards, and refuses (or
clamps, throttles, downgrades or holds for approval) anything that does not fit. A refused request never reaches the
provider and costs $0.

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key="dow_sk_...")   # a Denial of Wallet project key
client.chat.completions.create(model="gemini-2.5-flash-lite", max_tokens=200,
                               messages=[{"role": "user", "content": "hi"}],
                               extra_headers={"X-DoW-Run": "report-42", "X-DoW-Agent": "researcher"})
```

## Why

Leaked keys and runaway agents turn into bills within hours: a stolen Gemini key that normally spent about $180 a month
ran up $82,314 in 48 hours ([The Register](https://www.theregister.com/2026/03/03/gemini_api_key_82314_dollar_charge/)),
and METR reported having "no way ... to put a spending limit on keys"
([ITPro](https://www.itpro.com/security/cyber-attacks/hackers-ran-up-a-usd600-000-ai-bill-after-swiping-api-keys-says-metr-and-nobody-realized-for-weeks)).
Provider billing alerts arrive after the money is spent. Denial of Wallet puts the limit in the request path.

## What it does

- **Pre-request reservation** of the worst-case cost on every budget in scope, atomically in Postgres, so concurrent
  requests cannot overspend. Parameters whose cost cannot be bounded are refused, not forwarded.
- **Budgets** per project, API key, agent and run, lifetime and daily or monthly windows, request caps, fan-out caps.
- **Graduated interventions**: ALLOW, WARN, THROTTLE, CLAMP, DOWNGRADE, HOLD (human approval), BLOCK.
- **Run hierarchies**: child runs are charged to every ancestor, so a parent's limit bounds its whole subtree.
- **Digital Twin plans**: a run's budget comes from a pre-run cost plan; if no plan fits policy, the run is held for an
  operator instead of running.
- **Ledger and evidence**: integer micro-USD accounting, settlement from provider usage, fail-closed handling of every
  failure mode, per-request lifecycle traces, reproducible hashed evidence packages, provenance on every number.
- **Operators**: accounts with roles, TOTP second factor, per-project scope, a hash-chained (tamper-evident) audit
  log, and the Security Lab console at `/lab`. Report vulnerabilities as described in [SECURITY.md](SECURITY.md).
- **Python SDK** with typed errors and nine runnable examples.

## Quickstart (no provider key needed)

```bash
cp deploy/env.development.example .env
docker compose up -d --build
docker compose exec gateway python -m app.gateway.cli create-project --name demo --budget-usd 1 --mock --with-key
```

Then follow [docs/quickstart.md](docs/quickstart.md). For live use, set `GEMINI_API_KEY` and run the
[live validation harness](docs/live-validation.md) first (at most $0.05).

## Status

Version **1.0.0-rc1**. All behaviour is tested against a built-in mock provider on SQLite and PostgreSQL. **Live
validation against Gemini passed** on 2026-12-08 with `gemini-3.5-flash-lite`: safe, reasoning and concurrency checks
ran with real requests and every charge re-computed exactly. See [docs/gemini.md](docs/gemini.md). A 4-replica load
test showed no overspend under 200 simultaneous requests ([report](docs/reports/load-test-2026-12-08.md)). No
formal security audit has been done. See [docs/AUDIT.md](docs/AUDIT.md) for the capability matrix.

**Evaluating it for a team or company:** [docs/enterprise.md](docs/enterprise.md) has a two-week pilot plan and
security questionnaire answers. **Running it in production:** [docs/production.md](docs/production.md) covers an empty server to a live gateway:
HTTPS, backups, metrics and alerts. Day-to-day operation is in [docs/operations.md](docs/operations.md).

## Documentation

[docs/README.md](docs/README.md): installation, configuration, SDK, budget policies, interventions, approvals,
multi-agent runs, Digital Twin, ledger, Security Lab, deployment (backup, restore, rollback), security,
troubleshooting and the API reference.

## Repository

| Path | |
|---|---|
| `backend/app/gateway` | Gateway, firewall, ledger, admin API, Security Lab |
| `backend/migrations` | Alembic migrations |
| `backend/tests` | Test suite (SQLite; Postgres with `DOW_TEST_POSTGRES_URL`) |
| `backend/benchmark` | Mock benchmarks; frozen results under `results/` |
| `backend/tools` | Live validation harness, smoke test, mock upstream, API doc generator |
| `1st_trial` | Digital Twin engine (cost simulation and plan selection) |
| `sdk/python` | `dow_sdk` and examples |
| `OVERVIEW.md` | The original concept document (historical) |
