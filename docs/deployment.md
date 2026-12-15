# Deployment

Reference for running the gateway in production. For a free public deployment on Render and Neon, see
[cloud deploy](cloud-deploy.md). For a step-by-step setup on one server (HTTPS, backups,
monitoring), start with [production](production.md); for alerts and day-to-day operation, see
[operations](operations.md).

## Production checklist

1. `cp deploy/env.production.example .env` and replace every `REPLACE_WITH_GENERATED_SECRET`
   (`python -c "import secrets; print(secrets.token_urlsafe(32))"`). Prefer `*_FILE` variables with your platform's
   secret store.
2. Put a TLS-terminating reverse proxy (nginx, Caddy, a cloud load balancer) in front of the gateway. Compose binds the
   gateway to `127.0.0.1:8000` by default (`DOW_BIND`). Set `DOW_TRUST_PROXY_HEADERS=1` only when that proxy sets
   `X-Forwarded-For`. HSTS is on in production.
3. `docker compose up -d --build` (or build the image with `--build-arg DOW_GIT_COMMIT=$(git rev-parse HEAD)` so every
   request records the exact commit).
4. `docker compose exec gateway python -m app.gateway.cli check-config`, then `curl /health/ready`.
5. Sign in at `/lab`. In production the first sign-in asks you to set up an authenticator app (TOTP); every operator
   does the same. Create named operator accounts (`POST /admin/operators`, optionally limited to `project_ids`), and
   **remove `DOW_BOOTSTRAP_ADMIN_PASSWORD`** from the environment. Leave `DOW_ADMIN_TOKEN` empty unless you need a
   break-glass token (it stops working once an admin exists unless `DOW_ADMIN_TOKEN_AFTER_SETUP=1`).
   Set `DOW_AUDIT_HMAC_KEY_FILE` to a secret the database administrators cannot read, and check the audit chain with
   `python -m app.gateway.cli audit-verify` (copy the printed head hash to your log archive).
6. Create projects with explicit budgets (see [budget policies](budget-policies.md)) and verify prices against the
   provider's pricing page; override with `DOW_PRICING_FILE` if they differ.
7. Run the [live validation harness](live-validation.md) once with your key before sending production traffic.

The application refuses to start in production with an insecure configuration (SQLite, short admin token, wildcard
or http origins, legacy API enabled): see [configuration](configuration.md#startup-validation).

## Topology

- The gateway is stateless apart from the database: run several replicas behind the proxy. Reservations are atomic in
  Postgres, so replicas cannot overspend a budget together.
- Every replica runs the reconciler. Expiry is idempotent (a reservation is closed once), so concurrent reconcilers are
  safe.
- Migrations run once, in the `migrate` service (or `python -m app.gateway.cli migrate` in your pipeline), before new
  gateway replicas start. The image sets `DOW_AUTO_MIGRATE=0`.
- The container runs as uid 10001 with a read-only root filesystem, no capabilities and `no-new-privileges`.
- Logs are JSON on stdout with credentials redacted; compose rotates them (json-file, 10 MB x 5).

## Acceptance test

`cd backend && python -m tools.acceptance` builds the image, starts a separate compose project (`dow-acceptance` on
127.0.0.1:18000) with a temporary env file of generated secrets (passed through `DOW_ENV_FILE`, which compose reads
instead of `.env`), runs the 30 release steps against mock-mode projects, restarts the stack, checks that state
persisted and writes `docs/reports/acceptance-<date>.md` and `.json`. `--no-build` reuses the image, `--keep` leaves
the stack running, `--base-url` targets an existing deployment. It makes no paid calls.

## Backup and restore

All state is in Postgres. Back up with `pg_dump` in custom format:

```bash
docker compose exec -T db pg_dump -U dow -d dow -Fc > dow-$(date +%F).dump
```

Restore into an empty database (stop the gateway first so nothing writes during the restore):

```bash
docker compose stop gateway
docker compose exec -T db psql -U dow -d postgres -c "DROP DATABASE dow" -c "CREATE DATABASE dow"
docker compose exec -T db pg_restore -U dow -d dow --no-owner < dow-2026-12-01.dump
docker compose run --rm migrate          # brings an older backup up to the current schema
docker compose start gateway
```

This procedure was run against the compose stack on 2026-12-01 (dump, restore into a new database, same project count
and schema revision `0011_twin_fail_closed`). Schedule the dump and copy it off the host; test a restore periodically.

**After a restore:** reservations that were held when the backup was taken are charged in full by the reconciler once
they pass `DOW_RESERVATION_TTL_S` (fail closed); a later real settlement cannot arrive for them, so correct them from
the provider's billing export with `POST /admin/requests/{id}/correct` if needed. Evidence packages exported before the
backup still verify against their own manifests.

## Migrations and rollback

```bash
python -m app.gateway.cli migrate --status         # current and latest revision
python -m app.gateway.cli migrate                  # upgrade to the latest
python -m app.gateway.cli migrate-down --to 0010_twin_plans --yes    # downgrade (drops what later revisions added)
```

Take a backup before upgrading. To roll back a release: stop the new gateway, run `migrate-down` to the previous
release's revision **with the new image** (it has the downgrade scripts), then start the old image. Downgrades drop
columns and tables added later, so data in them is lost; restoring the pre-upgrade backup is the alternative.
`tests/test_migrations.py` checks, on SQLite and Postgres, an upgrade of a Phase 2 database with data to the latest
revision, a downgrade to revision 0003 and back, and this rollback (`0011` to `0010` and forward).

## Upgrading

1. Back up. 2. Build or pull the new image. 3. `docker compose run --rm migrate`. 4. `docker compose up -d gateway`.
5. `curl /health/ready` (its `schema` check names the current and expected revision if the migration did not run).
