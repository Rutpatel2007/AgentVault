# Configuration

All configuration comes from environment variables. The complete, commented list is
[`.env.example`](../.env.example); [`deploy/env.development.example`](../deploy/env.development.example) and
[`deploy/env.production.example`](../deploy/env.production.example) are starting points.

**Secrets never go in the repository.** Put them in the process environment, in an untracked `.env` file, or in a
mounted file: every secret also accepts a `NAME_FILE` variant (`GEMINI_API_KEY_FILE=/run/secrets/gemini`) for Docker
and Kubernetes secrets.

## Startup validation

The settings are read and validated once at startup. Every problem is listed at once and, in production, the
application refuses to start with any of them. `python -m app.gateway.cli check-config` runs the same checks without
starting anything.

Checks (errors in every environment unless marked):

- `DOW_ENV` is `development`, `production` or `test` (an unknown value is treated as production).
- `DOW_UPSTREAM_BASE_URL` is an http(s) URL; a live provider host must use https.
- Production: `DATABASE_URL` is set and is not SQLite (unless `DOW_ALLOW_SQLITE_IN_PRODUCTION=1` for a
  single-instance trial).
- `DOW_ADMIN_TOKEN`, if set, is at least 32 characters (a warning outside production).
- `DOW_ALLOWED_ORIGINS` never contains `*`; in production every origin is https.
- `DOW_LOG_LEVEL` and `DOW_LOG_FORMAT` are valid; numbers are integers in range.
- Production: `DOW_ENABLE_LEGACY_API` is refused (the hackathon dashboard API is unauthenticated).
- `DOW_BOOTSTRAP_ADMIN_USERNAME` and `..._PASSWORD` are set together, password 12+ characters.
- Warnings: no provider key (only mock-mode projects can make requests); no way to create the first admin.

## Variables

| Variable | Default | Purpose |
|---|---|---|
| `DOW_ENV` | `development` | `production` enables the strict checks, JSON logs, HSTS, and disables `/docs` |
| `DOW_LOG_LEVEL` / `DOW_LOG_FORMAT` | `INFO` / `text` (`json` in production) | Logs are redacted (API keys, bearer tokens, `key=` query parameters) |
| `DOW_ALLOWED_ORIGINS` | empty (same origin only) | CORS origins for a separate browser front end |
| `DOW_ENABLE_API_DOCS` | on in development | Serve `/docs` and `/openapi.json` |
| `DOW_TRUST_PROXY_HEADERS` | `0` | Use `X-Forwarded-For` for the login rate limit (only behind a proxy you control) |
| `DOW_TRUSTED_PROXY_HOPS` | `1` | Proxies that append to `X-Forwarded-For`; the client address is taken that many entries from the right, so a client cannot choose it |
| `DOW_HSTS` | on in production | `Strict-Transport-Security` header |
| `DATABASE_URL` | `sqlite:///./dow_gateway.db` | PostgreSQL in production |
| `DOW_AUTO_MIGRATE` | `1` (`0` in the image) | Migrate on startup; use the separate migrate step with several replicas |
| `DOW_BOOTSTRAP_ADMIN_USERNAME` / `_PASSWORD` | unset | Creates the first admin at startup only if no operator exists |
| `DOW_OPERATOR_SESSION_TTL_S` | `28800` | Operator session lifetime |
| `DOW_LOGIN_RATE_PER_MIN` | `10` | Login attempts per client address per minute (plus the 5-failure account lockout) |
| `DOW_ADMIN_TOKEN` | unset | Optional break-glass admin bearer token (32+ characters), audited as `bootstrap-admin` |
| `DOW_ADMIN_TOKEN_AFTER_SETUP` | `0` in production, else `1` | Keep accepting `DOW_ADMIN_TOKEN` after an enabled admin operator exists |
| `DOW_REQUIRE_MFA` | `1` in production, else `0` | Operators without a confirmed TOTP second factor can only enrol one |
| `DOW_AUDIT_HMAC_KEY` (or `_FILE`) | unset | Key for the audit log hash chain; keep it out of the database's reach |
| `GEMINI_API_KEY` | unset | The provider key. The only secret needed for live use |
| `GEMINI_MODEL` | `gemini-2.5-flash-lite` | Default model of the live validation harness and examples |
| `DOW_UPSTREAM_BASE_URL` | Gemini OpenAI-compatible endpoint | Any OpenAI-compatible API |
| `DOW_UPSTREAM_API_KEY` | `GEMINI_API_KEY` | Overrides the upstream key |
| `DOW_PROVIDERS` | unset | Extra providers used at once, e.g. `openai,anthropic`; requests go to the provider of their model ([providers.md](providers.md)) |
| `DOW_<ID>_API_KEY` (or `_FILE`) | the provider's usual variable (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, ...) | Key of one enabled provider |
| `DOW_<ID>_BASE_URL` | the preset's URL | Endpoint of one enabled provider (regional endpoint or proxy) |
| `DOW_UPSTREAM_TIMEOUT_S` | `120` | Provider request timeout |
| `DOW_EXECUTION_MODE` | derived from the upstream host | `live`, `mock` or `unverified`: the provenance label stored on each request |
| `DOW_PRICING_FILE` | unset | JSON overriding or adding model prices |
| `DOW_RESERVATION_TTL_S` | `600` | An unsettled reservation is charged in full after this long |
| `DOW_RECONCILE_INTERVAL_S` | `60` | Reconciler period |
| `DOW_MAX_BODY_BYTES` | `8000000` | Largest `/v1` request body (413 above it) |
| `DOW_ADMIN_MAX_BODY_BYTES` | `1000000` | Largest admin request body |
| `DOW_PUBLIC_URL` | unset (Render: `RENDER_EXTERNAL_URL`) | Public base URL, used for console links in [notifications](notifications.md) |
| `DOW_NOTIFY_INTERVAL_S` / `DOW_NOTIFY_DEDUPE_S` | `5` / `900` | Notification dispatcher period and repeat-collapsing window |
| `DOW_NOTIFY_ALLOW_PRIVATE_NETWORKS` | `0` | Allow notification channels on private, loopback or link-local addresses |
| `DOW_METRICS_TOKEN` (or `_FILE`) | unset | Bearer token for `GET /metrics` (Prometheus); unset means `/metrics` is 404 |
| `DOW_DB_POOL_SIZE` / `DOW_DB_MAX_OVERFLOW` | `10` / `5` | Postgres connections per replica (steady / burst) |
| `DOW_DB_POOL_TIMEOUT_S` | `10` | How long a request waits for a free connection before failing closed (503) |
| `POSTGRES_MAX_CONNECTIONS` | `200` | Compose only: Postgres `max_connections`; keep it above replicas x (pool + overflow) + 10 |
| `DOW_GIT_COMMIT` | from `git rev-parse` | Commit recorded on every request (a build argument of the image) |
| `DOW_LIVE_MAX_USD` | `0.05` | Spending ceiling of one live validation run |
| `DOW_LAB_ALLOW_LIVE` | `0` | Lets an admin run the Lab's runaway demo against the real provider (max $0.05) |
| `DOW_ENABLE_LEGACY_API` | `0` | Mounts the old hackathon dashboard API (development only) |
| `DOW_DOTENV` | `1` | `0` ignores any `.env` file in the working directory or its parents (the test suite sets it) |

## Prices

The default table in `twin_engine/providers/pricing.py` was checked against
https://ai.google.dev/gemini-api/docs/pricing on 2026-11-30 (paid tier, standard, text; output prices
include thinking tokens; 2.5 Pro and 3.1 Pro use the higher tier above 200K prompt tokens). Prices change:
re-check them, and override or add models with a `DOW_PRICING_FILE`, for example:

```json
{"llm_pricing": {"my-model": {"input_per_1m": 0.50, "output_per_1m": 3.00,
                              "long_context_threshold": 200000, "input_per_1m_long": 1.00, "output_per_1m_long": 4.50}}}
```

An announced price change can be entered ahead of time. From the `from` date (UTC) on, its rates replace the entry's:

```json
{"llm_pricing": {"gemini-3.6-flash": {"input_per_1m": 0.75, "output_per_1m": 3.75,
                                      "price_changes": [{"from": "2027-01-01", "input_per_1m": 1.50, "output_per_1m": 7.50}]}}}
```

Project policy (budgets, limits, interventions) is not environment configuration: it is stored per project and
changed through the admin API or CLI, and every change is audited. See [budget policies](budget-policies.md).
