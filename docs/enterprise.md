# Evaluating Denial of Wallet in an organization

This page is for the team deciding whether to run Denial of Wallet: platform, security and finance. It covers what
the product does, how to run a pilot, the answers most security questionnaires ask for, and what is not available yet.

## What it does, in one paragraph

Denial of Wallet is a gateway between your applications (and AI agents) and the LLM provider. It speaks the OpenAI
API, so an application changes only its base URL and key. Before forwarding a request, it reserves the request's
worst-case cost against every budget that applies (project, key, agent, run, day, month). If the reservation does not
fit, the request is refused, held for a human, made smaller or moved to a cheaper model, and never reaches the
provider. After the response, it charges the actual cost from the provider's usage report and releases the rest. Every
decision is logged with its reason. A runaway agent stops at its budget, not at the invoice.

## A two-week pilot

| Day | Step | Outcome |
|---|---|---|
| 1 | Deploy one server ([production](production.md)), about 30 minutes | HTTPS gateway, backups, monitoring |
| 1 | Live validation with your own provider key ([live validation](live-validation.md)) | Charges match the provider's usage exactly |
| 2 | One project for one team, with a total budget and a daily budget; a Slack channel for [notifications](notifications.md) | Alerts reach a person |
| 2-3 | Point one internal application at the gateway (change its base URL and key) | Real traffic, no code changes |
| 3-10 | Add agents with run budgets and request caps ([budget policies](budget-policies.md), [multi-agent runs](multi-agent.md)); turn on approvals for over-budget runs | Runaways stopped and visible |
| 10-14 | Compare the gateway's ledger with the provider's billing export, and review the audit log and evidence packages | A decision based on your own numbers |

Success criteria worth agreeing on beforehand:
- No request exceeds its budget. The ledger reconciles, and the overage counter stays at zero or is explained.
- Gateway overhead stays within what the applications tolerate. Measure p95 on the dashboard.
- The ledger matches the provider's billing within the provider's own rounding.
- Every refusal has a reason the application team understands.

## Security questionnaire answers

**Deployment model.** Self-hosted: you run the Docker image in your own cloud account or data center. No data is sent
to the authors of the software. The only outbound connections are to your LLM provider, to the notification
destinations you configure, and to the certificate authority (Let's Encrypt) if you use the HTTPS overlay.

**Data stored.** Postgres holds projects, budgets, API key hashes, operator accounts, and per-request metadata: model,
token counts, costs, decision, reasons, timings, provider response id. It also holds approvals and the audit log.
**Prompts and completions are never stored or logged**: they pass through memory only. Tests check that a marker in a
prompt never reaches the logs.

**Retention.** `cli purge` deletes request traces and sent notifications older than the ages you choose
([operations](operations.md#retention)). Run it on a schedule.

**Data residency.** Wherever you run the database. Requests go to the provider endpoint you configure.

**Subprocessors.** None from the software itself. Your LLM provider (for example Google for Gemini) processes the
prompts under your agreement with it. Note that Google's free tier allows Google to use prompts to improve its
products; use a billed account for real data.

**Encryption.** In transit: TLS at the reverse proxy (HTTPS overlay, HSTS on in production), and TLS to the provider.
At rest: use your platform's disk or managed-Postgres encryption. The application does not add its own encryption
layer.

**Authentication.**
- Applications use per-project API keys. Only a SHA-256 hash is stored; the key is shown once and can be revoked.
- Operators use their own accounts: scrypt password hashes, account lockout and a login rate limit.
- A TOTP second factor is required in production.
- Roles are viewer, operator and admin, optionally limited to specific projects. Sessions expire after 8 hours.
- SSO (OIDC/SAML) is not available yet.

**Audit.** Every administrative action, approval, export and denied access attempt is written to an audit log. The
log is hash-chained (HMAC-keyed when `DOW_AUDIT_HMAC_KEY` is set). `audit-verify` detects any edit, deletion or
truncation. Evidence packages export a project's records with SHA-256 manifests.

**Availability.** Several replicas behind the proxy share one Postgres; budgets stay exact across replicas (load
tested). If the database is unavailable, requests are refused, not let through (fail closed). See
[operations](operations.md#what-fails-open-and-what-fails-closed).

**Backups and recovery.** Daily `pg_dump` with retention and checksums. CI rehearses a restore on every push, and you
can run the same rehearsal against your deployment.

**Secure development.** Every change runs:
- the full test suite on SQLite and Postgres, plus security regression tests (every admin route needs credentials,
  every mutating route refuses a viewer, keys from one project cannot read another's data, and no secrets or prompts
  reach the logs);
- static analysis (ruff, mypy) and a dependency vulnerability audit (pip-audit);
- a 30-step acceptance test against the Docker image.

Releases ship a multi-architecture image with an SBOM and a signed build-provenance attestation ([releasing](releasing.md)).

**Vulnerability management.** Private reporting through GitHub, with acknowledgement within 3 business days
([SECURITY.md](../SECURITY.md)). The threat model is in [threat-model.md](threat-model.md).

**Independent assessment.** No third-party penetration test or certification (SOC 2, ISO 27001) has been done yet.

## Support and versions

- Versions follow semantic versioning. Database migrations run forward automatically, and every release can be rolled
  back one step (`migrate-down`); see [deployment](deployment.md#migrations-and-rollback).
- Changes are listed in [CHANGELOG.md](../CHANGELOG.md). Behaviour changes are called out under "Changed".
- The latest minor version gets security fixes ([SECURITY.md](../SECURITY.md#supported-versions)).

## Not available yet

- SSO (OIDC/SAML) and SCIM provisioning.
- A hosted (SaaS) offering. Today you run it yourself.
- Providers that do not speak the OpenAI API natively. Any OpenAI-compatible endpoint works if its models are priced.
- Deleting request records themselves. `cli purge` removes old traces and notifications; the ledger rows are kept.
- A third-party penetration test and compliance certifications.
- A software license. Until one is published in the repository, ask the authors before any use beyond evaluation.
