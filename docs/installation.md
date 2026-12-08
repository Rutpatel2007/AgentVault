# Installation

## Requirements

- Docker 24+ with Compose v2 (recommended), **or** Python 3.11+ (3.13 is what the image and CI use).
- PostgreSQL 14+ for production (16 is tested). SQLite is supported for local development and tests only.
- For live traffic, a provider key: a Gemini API key from Google AI Studio. Nothing else is needed from the provider
  side; the gateway uses Gemini's OpenAI-compatible endpoint.

## Docker Compose (recommended)

```bash
cp deploy/env.development.example .env       # or deploy/env.production.example, see deployment.md
docker compose up -d --build
```

Services:

| Service | What it does |
|---|---|
| `db` | `postgres:16-alpine`, data in the `pgdata` volume. Requires `POSTGRES_PASSWORD`. |
| `migrate` | One-shot `python -m app.gateway.cli migrate`; the gateway starts only after it succeeds, so several replicas never race on the schema. |
| `gateway` | The gateway, admin API and Security Lab on `${DOW_BIND:-127.0.0.1:8000}`. Read-only root filesystem, all capabilities dropped, non-root user (uid 10001), health check on `/health/ready`. |
| `mock-upstream` | Optional (`--profile mock`): a standalone mock OpenAI-compatible server. Not needed for mock-mode projects, which use the in-process mock. |

Behind a TLS-inspecting proxy, pass the proxy CA as a build secret (it is not baked into the image):

```bash
docker build --secret id=ca,src=/path/to/ca.pem --build-arg HTTPS_PROXY=$HTTPS_PROXY -t denial-of-wallet:1.0.0-rc1 .
```

## Plain Python

```bash
cd backend
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
python -m app.gateway.cli check-config        # validates the environment, prints every problem
python -m app.gateway.cli migrate             # SQLite file dow_gateway.db unless DATABASE_URL is set
uvicorn app.main:app --port 8000
python -m app.gateway.cli create-project --name demo --budget-usd 1 --mock --with-key
```

## SDK

```bash
pip install -e "sdk/python[openai]"
```

## Verify the install

```bash
curl -s http://127.0.0.1:8000/health          # liveness and version
curl -s http://127.0.0.1:8000/health/ready    # database, schema version, reconciler, provider
cd backend && python -m pytest -q tests       # set DOW_TEST_POSTGRES_URL to also run against Postgres
```

`/health/ready` returns 503 with the failing check named (never a secret) if the database is unreachable, the schema
is not at the latest migration, or the reconciler has stopped. "provider: not configured" is not a failure: mock-mode
projects still work, and provider-mode projects are refused with 503 `upstream_not_configured` (fail closed).
