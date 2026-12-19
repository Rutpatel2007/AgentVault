# Denial of Wallet documentation

Denial of Wallet (DoW) is an OpenAI-compatible gateway that enforces spending limits on LLM traffic before a request
reaches the provider. Version 1.0.0-rc1.

| Start here | |
|---|---|
| [Quickstart](quickstart.md) | First mock request in about five minutes, no provider key needed |
| [Installation](installation.md) | Docker Compose, a plain Python install, and requirements |
| [Configuration](configuration.md) | Every environment variable and the startup checks |
| [Architecture](architecture.md) | Components, request path and data model |

| Using it | |
|---|---|
| [Authentication](authentication.md) | Project API keys, operator accounts and roles |
| [Python SDK](sdk.md) | `dow_sdk`, typed errors and the nine examples |
| [Budget policies](budget-policies.md) | Scopes, windows, request caps and reasoning reserves |
| [Interventions](interventions.md) | ALLOW, WARN, THROTTLE, CLAMP, DOWNGRADE, HOLD, BLOCK and every response code |
| [Approvals](approvals.md) | The HOLD workflow and operator decisions |
| [Notifications](notifications.md) | Slack and signed webhooks for approvals, held runs, blocks, warnings, overages |
| [Multi-agent runs](multi-agent.md) | Parent and child runs, fan-out caps and roll-up |
| [Digital Twin](digital-twin.md) | Pre-run cost plans, fail-closed selection, held runs and accuracy |
| [Ledger and settlement](ledger.md) | Reservations, settlement, failure behaviour, traces and evidence |
| [Security Lab](security-lab.md) | The operator console at `/lab` |
| [API reference](api-reference.md) | Generated from the OpenAPI schema |
| [Benchmarks](benchmarks.md) | Reproducible mock benchmarks and their frozen results |

| Operating it | |
|---|---|
| [Evaluating it](enterprise.md) | For platform, security and finance teams: pilot plan, security questionnaire answers, what is missing |
| [Cloud deploy](cloud-deploy.md) | Free public deployment on Render + Neon: HTTPS, Postgres, first sign-in, demo accounts |
| [Production](production.md) | From an empty server to a live gateway: HTTPS, backups, monitoring, checklist |
| [Operations](operations.md) | Metrics, alerts and their runbook, fail-closed behaviour, retries, prices, capacity |
| [Deployment](deployment.md) | Production settings, backups, restore and migration rollback |
| [Security](security.md) | Threat model, controls and what is not covered |
| [Troubleshooting](troubleshooting.md) | Common errors and how to read them |
| [Live validation](live-validation.md) | The paid, opt-in Gemini validation harness |
| [Gemini](gemini.md) | How the gateway talks to Gemini and the known limits |
| [Providers](providers.md) | OpenAI, Anthropic, Groq, DeepSeek, Mistral, xAI and others, several at once; testing one with your key |
| [Capability audit](AUDIT.md) | What is implemented, tested and validated |
| [Security review](security-review.md) | The release security review: checks, findings, remaining risk |
| [Known limitations](known-limitations.md) | What this release does not do |
| [Releasing](releasing.md) | Version tags, signed multi-architecture images, SDK packages |
| [Release notes](release-notes-1.0.0-rc1.md) and [final report](reports/final-engineering-report.md) | 1.0.0-rc1 |

Every number the product reports carries a provenance label: `LIVE_PROVIDER` (observed from a real provider),
`MOCK_PROVIDER` (observed from the built-in mock), `DERIVED` (computed by the gateway), `SIMULATED` (a Digital Twin
prediction) or `UNVERIFIED`. Results from mock traffic are never presented as live measurements.
