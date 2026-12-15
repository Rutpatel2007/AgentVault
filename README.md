# AgentVault

**A runtime economic firewall for AI agents.** AgentVault sits between your agents and the LLM provider and enforces
spending limits *before* a request is forwarded, so a runaway loop, a leaked key or a misbehaving agent cannot turn
into a surprise bill.

[![CI](https://github.com/Rutpatel2007/AgentVault/actions/workflows/ci.yml/badge.svg)](https://github.com/Rutpatel2007/AgentVault/actions/workflows/ci.yml)
![Version](https://img.shields.io/badge/version-1.0.0--rc1-blue)
![Python](https://img.shields.io/badge/python-3.13-blue)
![Console](https://img.shields.io/badge/console-React%20%2B%20TypeScript-61dafb)

---

## The problem

Provider billing alerts arrive after the money is already spent. A stolen Gemini key that normally spent about $180 a
month ran up **$82,314 in 48 hours**
([The Register](https://www.theregister.com/2026/03/03/gemini_api_key_82314_dollar_charge/)), and research teams
have reported having no way to put a hard spending limit on an API key
([ITPro](https://www.itpro.com/security/cyber-attacks/hackers-ran-up-a-usd600-000-ai-bill-after-swiping-api-keys-says-metr-and-nobody-realized-for-weeks)).
Autonomous agents make this worse: they call models in loops, spawn sub-agents and retry on their own.

## What AgentVault does

AgentVault is an **OpenAI-compatible gateway**. Your application keeps using the OpenAI SDK and changes only the
`base_url` and the API key. For every request the gateway:

1. **Authenticates** the project key and checks the request against policy (allowed models, bounded parameters).
2. **Reserves the worst-case cost** atomically on every budget in scope (project, API key, agent and run).
3. **Decides**: allow, warn, throttle, clamp `max_tokens`, downgrade the model, hold for human approval, or block.
4. **Forwards** only what fits, then **settles** the real cost from the provider's reported usage.

A refused request never reaches the provider and costs **$0**.

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key="dow_sk_...")   # an AgentVault project key
client.chat.completions.create(
    model="gemini-2.5-flash-lite",
    max_tokens=200,
    messages=[{"role": "user", "content": "hi"}],
    extra_headers={"X-DoW-Run": "report-42", "X-DoW-Agent": "researcher"},  # optional run and agent scopes
)
```

## Architecture

```
  agent / app ──OpenAI SDK or dow_sdk──▶  AgentVault gateway  ──▶  LLM provider (OpenAI-compatible API)
                                           │
                                           ├─ Firewall      authenticate, policy, bound output, reserve
                                           ├─ Ledger        budgets, reservations, settlement, audit (Postgres)
                                           ├─ Reconciler    expires stale reservations
                                           ├─ Digital Twin  pre-run cost plans, fail-closed plan selection
                                           └─ Admin API     operators, roles, approvals, evidence
                                                 ▲
                                        AgentVault console (React)
```

## Features

| Area | What you get |
|---|---|
| **Budgets** | Per project, API key, agent and run; lifetime plus daily and monthly windows; request caps and fan-out caps |
| **Graduated interventions** | `ALLOW`, `WARN`, `THROTTLE`, `CLAMP`, `DOWNGRADE`, `HOLD` (human approval), `BLOCK` |
| **Concurrency-safe accounting** | Integer micro-USD ledger, one atomic reservation per budget, no overspend under parallel load |
| **Multi-agent runs** | Child runs are charged to every ancestor, so a parent's limit bounds its whole subtree |
| **Digital Twin** | Simulates a task's cost under several plans before it runs; if no plan fits policy, the run is held |
| **Fail-closed by design** | Parameters whose cost cannot be bounded are refused, not forwarded; every failure mode is handled |
| **Audit and evidence** | Hash-chained, tamper-evident audit log; per-request lifecycle traces; reproducible evidence packages |
| **Operators** | Accounts with roles, TOTP second factor, per-project scope, Slack and signed-webhook notifications |
| **Console** | Live monitor, projects, agents, budgets and policies, Digital Twin, Security Lab, audit, alerts |
| **Python SDK** | `dow_sdk` with typed errors, approval and plan waiting, and runnable examples |

## Quickstart

No provider key is needed: the gateway ships with a built-in mock provider.

```bash
cp deploy/env.development.example .env
docker compose up -d --build
docker compose exec gateway python -m app.gateway.cli create-project --name demo --budget-usd 1 --mock --with-key
```

Then follow the [quickstart guide](docs/quickstart.md). For live traffic, set `GEMINI_API_KEY` and run the
[live validation harness](docs/live-validation.md) first (it spends at most $0.05). To watch every feature with real
requests in the console, see the [live demo](docs/live-demo.md).

## Repository layout

| Path | Contents |
|---|---|
| [`backend/`](backend) | FastAPI gateway: firewall, ledger, admin API, Security Lab, migrations, tests, benchmarks, tools |
| [`frontend/`](frontend) | AgentVault console (React, TypeScript, Vite, Tailwind) |
| [`twin_engine/`](twin_engine) | Digital Twin engine: cost simulation, plan selection, shared pricing table |
| [`sdk/python/`](sdk/python) | Python SDK (`dow_sdk`) and examples |
| [`deploy/`](deploy) | Environment templates, HTTPS, backups, observability |
| [`docs/`](docs/README.md) | Full documentation, reports and the original concept document |
| [`.github/workflows/`](.github/workflows) | CI, live validation and release pipelines |

## Status and evidence

- **Version 1.0.0-rc1.** All behaviour is tested against the mock provider on SQLite and PostgreSQL in CI.
- **Live validation against Gemini passed**: safe, reasoning and concurrency checks with real requests, every charge
  re-computed exactly ([details](docs/gemini.md)).
- **Load test**: 4 gateway replicas, 200 simultaneous requests, no overspend
  ([report](docs/reports/load-test-2026-12-08.md)).
- No formal third-party security audit yet. See the [capability matrix](docs/AUDIT.md) and
  [known limitations](docs/known-limitations.md).

## Documentation

| | |
|---|---|
| Getting started | [Quickstart](docs/quickstart.md), [Installation](docs/installation.md), [Configuration](docs/configuration.md) |
| Concepts | [Architecture](docs/architecture.md), [Budget policies](docs/budget-policies.md), [Interventions](docs/interventions.md), [Digital Twin](docs/digital-twin.md), [Ledger](docs/ledger.md) |
| Using it | [Python SDK](docs/sdk.md), [Approvals](docs/approvals.md), [Multi-agent runs](docs/multi-agent.md), [API reference](docs/api-reference.md) |
| Operating it | [Cloud deploy (free)](docs/cloud-deploy.md), [Production](docs/production.md), [Operations](docs/operations.md), [Deployment](docs/deployment.md), [Troubleshooting](docs/troubleshooting.md) |
| Security | [Security model](docs/security.md), [Threat model](docs/threat-model.md), [Security Lab](docs/security-lab.md), [Reporting vulnerabilities](SECURITY.md) |
| Evaluating it | [For teams and companies](docs/enterprise.md) |

The full index is in [docs/README.md](docs/README.md). Release history is in [CHANGELOG.md](CHANGELOG.md).

## Development

```bash
# Backend
cd backend
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -q

# Digital Twin engine
cd twin_engine && python -m pytest -q tests

# Console
cd frontend && npm ci && npx tsc -b && npx eslint . && npx vitest run && npx vite build
```

CI never calls a paid provider: every test runs against the in-process mock, and the suite refuses non-loopback
network connections.

## Author

Built by [Rut Patel](https://github.com/Rutpatel2007).
