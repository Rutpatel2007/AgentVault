# Production: from an empty server to a live gateway

This guide deploys Denial of Wallet on one Linux server with Docker: HTTPS with automatic certificates, Postgres,
daily backups, and monitoring with alerts. It takes about 30 minutes. For larger setups (managed Postgres, Kubernetes),
the same pieces apply; see [deployment](deployment.md) for the reference and [operations](operations.md) for running it.

## What you need

- A Linux VM with 2 vCPU, 4 GB RAM and 40 GB disk (any cloud: AWS Lightsail or EC2, Google Compute Engine, Azure,
  Hetzner, DigitalOcean). Docker Engine 24+ with the compose plugin.
- A DNS name pointing at the VM (`dow.example.com`), and ports 80 and 443 open to the internet. Leave every other port
  closed, SSH included, except to your own address.
- A Gemini API key with billing enabled. On the free tier Google limits requests per minute and can use your
  prompts to improve its products. The free tier is fine for a trial, not for production traffic.

## 1. Configure

```bash
git clone https://github.com/Rutpatel2007/AgentVault.git && cd AgentVault
cp deploy/env.production.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(32))"     # run once per REPLACE_WITH_GENERATED_SECRET
```

In `.env`, set every `REPLACE_WITH_GENERATED_SECRET`, then `GEMINI_API_KEY`, `DOW_DOMAIN`, `ACME_EMAIL` and
`DOW_ALLOWED_ORIGINS=https://<your domain>`. Run `chmod 600 .env`. If your platform has a secret store, use the
`*_FILE` variants instead (for example `GEMINI_API_KEY_FILE=/run/secrets/gemini`).

Save the metrics token for Prometheus too:

```bash
grep ^DOW_METRICS_TOKEN= .env | cut -d= -f2- > deploy/observability/metrics_token && chmod 600 deploy/observability/metrics_token
```

## 2. Start

```bash
export COMPOSE_FILE=docker-compose.yml:deploy/https/docker-compose.https.yml:deploy/backup/docker-compose.backup.yml:deploy/observability/docker-compose.observability.yml
docker compose up -d --build
docker compose exec gateway python -m app.gateway.cli check-config
curl -s https://dow.example.com/health/ready
```

This starts Postgres, runs the migrations once, then starts the gateway, Caddy (HTTPS, certificate from Let's
Encrypt), the backup job, Prometheus and Grafana. Only Caddy is reachable from outside. To reach Grafana
(`127.0.0.1:3000`), use an SSH tunnel: `ssh -L 3000:127.0.0.1:3000 you@server`.

To run more gateway replicas: `docker compose up -d --scale gateway=3`. Caddy spreads requests across all of them,
and Prometheus finds each one through Docker's DNS.

## 3. First sign-in

Open `https://dow.example.com/lab` and sign in with `DOW_BOOTSTRAP_ADMIN_USERNAME` and its password. You are asked to
set up an authenticator app before anything else. Then:

1. Create a named operator account for each person (Operators), each with its own second factor. Give it the
   `viewer`, `operator` or `admin` role, and limit it to its projects where that fits.
2. Delete `DOW_BOOTSTRAP_ADMIN_PASSWORD` from `.env` and run `docker compose up -d gateway`.
3. Run `docker compose exec gateway python -m app.gateway.cli audit-verify`. Store the printed `head_hash` outside
   the server.

## 4. Validate against the real provider

```bash
docker compose exec gateway python -m tools.live_validation --model gemini-3.5-flash-lite --max-usd 0.20 --out /tmp/live
docker compose cp gateway:/tmp/live ./live-validation-results     # keep the report
```

It asks before spending. It sends seven small checks (about $0.0002 at paid prices) and fails if any charge
differs from what the provider reports. To repeat it every week, see
[operations](operations.md#scheduled-live-validation).

## 5. Onboard an application

Create a project with a budget, then create an API key for it (Projects, in the console). Point the application's
OpenAI client at `https://dow.example.com/v1` with that key. Nothing else in the application changes. See the
[quickstart](quickstart.md) and the [Python SDK](sdk.md) for run budgets, approvals and agent trees.

## 6. Day 2

- **Alerts:** Prometheus evaluates the rules in `deploy/observability/alerts.yml`. Connect an Alertmanager to receive
  them by email, Slack or a pager. Each alert has a runbook entry in [operations](operations.md#alerts).
- **Backups:** dumps go to `./backups` every day, 14 kept. Copy them off the server (for example
  `rclone sync backups remote:dow-backups` from cron), and rehearse a restore monthly
  (`cd backend && python -m tools.restore_rehearsal --project agentvault --env-file ../.env`).
- **Upgrades:** take a backup, `git pull`, `docker compose up -d --build`. The migrate step runs first and the gateway
  starts only if it succeeds. See [deployment](deployment.md#upgrading).
- **Prices:** check the provider's pricing page monthly and follow [price changes](operations.md#price-changes).
- **Certificates** renew automatically. Caddy keeps them in the `dow-caddy-data` volume.

## Checklist before real traffic

- [ ] `check-config` reports no errors and no warnings you have not accepted
- [ ] `/health/ready` is `ready` over HTTPS, and `http://` redirects to `https://`
- [ ] Every operator has a second factor; the bootstrap password is removed
- [ ] `DOW_AUDIT_HMAC_KEY` is set and stored somewhere the database administrators cannot read
- [ ] Live validation passed with your key and model
- [ ] Alerts are delivered somewhere a person sees them (send a test alert)
- [ ] A backup exists off the server, and a restore rehearsal passed
- [ ] Each project has a total budget and, for agents, run budgets or request limits
