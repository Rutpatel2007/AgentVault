# Operations

How to run Denial of Wallet in production: monitoring, alerts and what to do about each one, what fails open and what
fails closed, provider errors, price changes, backups and capacity. Deployment itself is in
[production](production.md) and [deployment](deployment.md).

## Monitoring

Set `DOW_METRICS_TOKEN` (or `DOW_METRICS_TOKEN_FILE`) to a long random value. `GET /metrics` then answers in the
Prometheus text format to `Authorization: Bearer <token>`; without the variable it returns 404. The HTTPS overlay
never serves `/metrics` publicly: Prometheus scrapes the gateway on the internal network.

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))" > deploy/observability/metrics_token
# put the same value in .env as DOW_METRICS_TOKEN, and set GRAFANA_ADMIN_PASSWORD
docker compose -f docker-compose.yml -f deploy/observability/docker-compose.observability.yml up -d
```

Prometheus (127.0.0.1:9090) loads the alert rules in `deploy/observability/alerts.yml`. Grafana (127.0.0.1:3000) has
the "Denial of Wallet: overview" dashboard. Add an Alertmanager (or your existing one) to deliver alerts to email,
Slack or a pager. Already run Prometheus? Use `prometheus.yml` and `alerts.yml` from that folder.

| Metric | Type | Meaning |
|---|---|---|
| `dow_decisions_total{action,code}` | counter | Every firewall decision: ALLOW, WARN, CLAMP, THROTTLE, BLOCK, HOLD, with the error code |
| `dow_firewall_unavailable_total` | counter | Requests blocked because authorization itself failed (fail closed) |
| `dow_upstream_outcomes_total{outcome}` | counter | Provider result: `ok`, `http_429`, `http_503`, ..., `connect_error`, `request_error` |
| `dow_settlements_total{status,basis}` | counter | Settled or released reservations; `basis` is provider, estimated, reserved or none |
| `dow_settlement_failures_total` | counter | Settlements that failed and are left to the reconciler |
| `dow_charged_micro_usd_total` | counter | Money charged to budgets (micro-USD) |
| `dow_overage_micro_usd_total` | counter | Money charged above the reserved worst case |
| `dow_gateway_overhead_seconds` | histogram | Receive to forward: authentication, policy and reservation |
| `dow_provider_latency_seconds{stream}` | histogram | Forward to provider response headers |
| `dow_reservations_held`, `..._held_micro_usd`, `..._overdue` | gauge | Shared state, read from the database |
| `dow_approvals_pending` | gauge | Approval requests waiting for an operator |
| `dow_audit_head_seq` | gauge | Newest audit event in the hash chain |
| `dow_ready`, `dow_reconciler_age_seconds` | gauge | This replica's readiness and reconciler freshness |

Counters and histograms are per replica, so sum them across replicas. Gauges read from the database are the same on
every replica, so use `max()`. Labels are fixed lists (no project names, keys or prompt text), so cardinality stays
small.

## Alerts

Each alert in `alerts.yml` links here. "Page" means act now; "ticket" means act during working hours.

### DowGatewayDown
A replica stopped answering. Check `docker compose ps` and `docker compose logs gateway`. With several replicas,
the proxy skips the dead one and traffic continues. The container restarts automatically (`restart: unless-stopped`).

### DowNotReady
A replica fails `/health/ready` (database, schema or reconciler) and refuses every request (fail closed). Run
`curl -s localhost:8000/health/ready` on the host: the `checks` field names the problem. A schema mismatch means
migrations did not run (`docker compose run --rm migrate`). A database failure means Postgres is down or out of
connections.

### DowFirewallUnavailable
Authorization raised an error, so requests were refused with 503 `firewall_unavailable`. Agents are stopped, but no
money is spent. The logs carry the exception (`Authorization failed; blocking request`). This is almost always the
database; see DowNotReady.

### DowReconcilerStalled
No reconciler pass for 10 minutes. Expired reservations are not being charged and stuck approvals are not expiring.
Restart the replica. If it keeps stalling, look for database lock waits.

### DowSettlementFailures
A request finished but its settlement could not be written. Its reservation stays held and is charged in full when it
expires (fail closed): budgets may look fuller than they are for up to `DOW_RESERVATION_TTL_S`. Fix the database
problem. Afterwards, compare with the provider's billing export and correct individual requests with
`POST /admin/requests/{id}/correct` if needed.

### DowOverage
The provider billed more than a reservation's worst case. The usual cause is hidden reasoning tokens on a model that
cannot switch reasoning off (Gemini 2.5 Pro, 3.x and 4.x). The overage is charged in full and the budgets see it at
once. Look at the request (`GET /admin/requests/{id}`, `uncertainty` and `provider_usage`). Lower `max_output_tokens`
for that project, or use a model where reasoning can be turned off.

### DowReservationsOverdue
Held reservations are past their expiry. The reconciler should charge them within one interval. If this persists,
see DowReconcilerStalled.

### DowApprovalsWaiting
An agent has waited more than 30 minutes for an operator. Approve or reject it in the console (`/lab`, Approvals).
Approvals expire on their own after the configured time.

### DowProviderErrors
More than 5% of forwarded requests fail at the provider. Check the outcome label on the dashboard:
- `http_429`: you are over the provider's rate limit or quota. On the Gemini free tier this happens at low volume
  (3.5 Flash Lite: 15 requests per minute). Enable billing or lower concurrency.
- `http_503`: the provider is overloaded. These are not billed and the reservation is released.
- `connect_error`: the provider cannot be reached from the host (network or DNS).

### DowProviderAuthFailing
The provider rejected the API key (401 or 403). The key was revoked, expired or restricted. Replace `GEMINI_API_KEY`
and restart the gateway.

### DowGatewayOverheadHigh
The firewall takes more than 250 ms at p95 before forwarding. This is almost always database latency. Check Postgres
CPU, connections and locks, and that the gateway and database are in the same region.

## What fails open and what fails closed

The rule is that money is never spent without a budget check. Every case where the gateway cannot be sure fails
closed: it refuses the request or charges the worst case.

| Situation | Behaviour | Why |
|---|---|---|
| Database down or slow | Requests refused (503 `firewall_unavailable`); readiness fails | No budget check, no spend |
| Schema behind the code | Readiness fails; the proxy stops routing to that replica | Old schema could miscount |
| Model has no price | Refused (`model_not_priced`) | Cost cannot be bounded |
| Provider returned an error status | Reservation released, nothing charged | Providers do not bill errors |
| Provider unreachable (connect failed) | Reservation released, nothing charged | The request never arrived |
| Provider reached, outcome unknown (timeout, cut connection) | Charged the full reservation | It may have been billed |
| Stream cut short, or no usage block | Charged from delivered text, or the full reservation if that cannot be estimated | Same |
| Settlement could not be written | Reservation held, then charged in full on expiry | Same |
| Digital Twin cannot plan a run | Run held for an operator | No admissible plan, no spend |
| Metrics or Grafana down | Nothing changes for traffic | Observability is not in the request path |
| Audit chain key missing | Chain still written with SHA-256; a warning at startup | Tamper evidence is weaker, not off |

Nothing fails open. To send traffic during a gateway outage you have to point applications at the provider
directly, and that deliberately removes the protection.

## Provider errors and retries (guidance for applications)

The gateway never retries a provider call. A retry after a response that was lost could be billed twice, and only the
application knows whether that is acceptable. Applications should:

- Retry `429` and `503` from the provider with exponential backoff and jitter (for example 1 s, 2 s, 4 s, at most
  3 tries). Each retry is a new request with a new reservation, and the failed one was released, so retries never
  double-count budget.
- Treat `402` and `429` with `error.type = "dow_firewall"` (budget exceeded, rate limit, approval pending) as
  decisions, not failures. The Python SDK raises `BudgetExceeded`, `ApprovalPending`, `RunHeld` and `Throttled`, and
  `Throttled.retry_after_s` says when to try again.
- Treat `503 firewall_unavailable` as "stop the agent", not "retry quickly": the budget could not be checked.
- Not retry `502 upstream_error` blindly. The request reached the provider and may have been billed; it was charged
  in full for that reason.

## Price changes

Prices live in `twin_engine/providers/pricing.py`. A dated change is an entry in that model's `price_changes`, applied
from 00:00 UTC on its `from` date. Requests are priced at the price in force when they are made.

When a provider announces a price change:
1. Add the dated entry (or override it without a release with `DOW_PRICING_FILE`, see
   [configuration](configuration.md#pricing)).
2. Run `cd backend && python -m pytest -q tests/test_release_dated_pricing.py`.
3. Run the live validation once: it re-computes every charge from the provider's usage report and fails on any
   mismatch with the gateway's ledger.

Check the provider's pricing page every month even without an announcement. A model that is missing from the table is
refused, never guessed.

## Scheduled live validation

`.github/workflows/live-validation.yml` runs the safe tier of the live validation every Monday (and on demand)
against the real Gemini API, at most $0.20 per run. It is off until you opt in. The steps are at the top of that file:
an environment `live-provider` with the `GEMINI_API_KEY` secret and you as required reviewer, then the
`LIVE_VALIDATION_ENABLED=true` variable. A failure means Google changed something the gateway relies on (usage
reporting, a price, a model's reasoning behaviour). Read the uploaded report before sending more traffic.

## Backups

`deploy/backup/docker-compose.backup.yml` dumps Postgres every day, keeps 14 dumps, and writes a SHA-256 checksum next
to each. Copy the backup folder off the host to storage with versioning. A rehearsal restores the newest state into
a scratch database and checks row counts, schema revision and the audit chain:

```bash
cd backend && python -m tools.restore_rehearsal --project <compose project> --env-file ../.env
```

CI runs this rehearsal after every acceptance test. Run it yourself after each upgrade and at least monthly. Restore
steps are in [deployment](deployment.md#backup-and-restore).

## Retention

Request records store metadata only (never prompts or completions). The bulk of the database is each request's
lifecycle trace. Prune old traces and sent notifications on a schedule:

```bash
python -m app.gateway.cli purge --trace-days 90 --notification-days 30          # counts only
python -m app.gateway.cli purge --trace-days 90 --notification-days 30 --yes    # deletes, recorded in the audit log
```

Request records, budgets, approvals and the audit log are kept, because reconciliation and the hash chain are
checked against them. Evidence packages exported later contain no trace for pruned requests, so export what you need
to keep first.

## Audit chain

`python -m app.gateway.cli audit-verify` re-computes the hash chain and exits 1 if anything was changed or removed.
Run it daily (cron or a CI job against a read replica) and archive the printed `head_hash` somewhere the database
administrators cannot write. Then even someone who can rewrite the database cannot rewrite history without detection.

## Capacity

`cd backend && python -m tools.load_test` starts 4 replicas on one Postgres. It checks that simultaneous requests
across replicas never overspend a budget, and it measures the firewall's overhead
([latest report](reports/load-test-2026-12-08.md)). Measured on a laptop with Docker Desktop:

- **Budget race:** 200 simultaneous requests across 4 replicas, with a budget that fits 25. Exactly 25 were allowed
  and 175 refused before the provider. No overspend, nothing left reserved, and the ledger reconciled.
- **Overhead:** 37 ms p50 and 66 ms p95 with one request at a time. Under 32 concurrent requests to one project:
  123 ms p50, 439 ms p95, and about 75 requests/s.

The overhead is mostly Postgres round trips, so keep the database in the same region as the gateway. All traffic of
one project updates the same budget rows, so a single project's throughput is bounded by those row locks. Different
projects scale independently.

Each replica opens at most `DOW_DB_POOL_SIZE + DOW_DB_MAX_OVERFLOW` connections (default 15). Keep Postgres
`max_connections` above replicas x 15 + 10. The first load test ran with 30 connections per replica and 4 replicas,
which exceeded Postgres's default of 100: about half of a burst was refused with 503 (fail closed, no overspend).
That run is why the pool is now bounded and compose raises `max_connections` to 200.
