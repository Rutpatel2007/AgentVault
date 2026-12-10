# Threat model

Denial of Wallet sits between an application and an LLM provider and decides, before each request, whether it may
spend money. This page lists what it protects, who it defends against, where the trust boundaries are, and which
control answers each threat. Every control listed is covered by an automated test (see
[security-review.md](security-review.md)).

## What is protected

| Asset | Why it matters |
| --- | --- |
| The organisation's money at the provider | The whole point: a leaked key or runaway agent must not turn into a bill |
| The provider API key | Whoever holds it can spend without any limit the gateway sets |
| Budgets, policies and approvals | Changing them is the easiest way to spend more |
| Gateway API keys (`dow_sk_...`) | They authorise spending inside a project |
| Operator accounts and sessions | They change budgets, approve overruns and revoke keys |
| The ledger and audit log | Evidence of who spent and who changed what |

## Trust boundaries

1. **Application to gateway.** Untrusted. Every `/v1` request needs a project API key; client headers never select a
   project or budget.
2. **Operator to admin API.** Authenticated per person (password + TOTP second factor, role, optional project scope).
3. **Gateway to provider.** The provider key is only sent to the configured provider host over https, never logged
   and never stored in the database (environment variable or mounted secret file).
4. **Gateway to database.** Trusted for availability; integrity of the audit log is checked by its hash chain.

## Threats and controls

| Threat | Control |
| --- | --- |
| Stolen gateway key used to spend | Every request reserves its worst-case cost before forwarding; project, key, agent and run budgets; per-key rate and new-scope caps; instant key revocation and kill switches |
| Runaway or looping agent | Run budgets and request caps, fan-out caps, graduated interventions (clamp, throttle, downgrade, hold) |
| Parameters whose cost cannot be bounded | Refused before the provider (search tools, audio, files, caching, service tiers) |
| Provider bills more than reserved (hidden reasoning) | Overage recorded and later requests stopped; reasoning reserved per documented budgets; 3.x and 4 models treated as always reasoning (confirmed live) |
| Concurrent requests racing a budget | Atomic reservations in the database; verified live (2 of 4 concurrent requests admitted to a budget for 2) |
| Password guessing on operator accounts | scrypt hashes, 5-failure lockout, per-address login rate limit, uniform errors, TOTP second factor required in production |
| Stolen operator password | TOTP second factor; codes cannot be replayed |
| Shared bootstrap admin token leaks | Production disables it once a real admin exists (`DOW_ADMIN_TOKEN_AFTER_SETUP`) |
| An operator acting outside their area | Roles (viewer, operator, admin) and per-project scope; out-of-scope requests get 404 and are audited |
| Insider edits the audit log in the database | Hash-chained audit events, keyed with `DOW_AUDIT_HMAC_KEY`; `audit-verify` names the first changed or missing event |
| Secrets in logs or error bodies | Credentials stored hashed; log redaction filter; tests check raw log records |
| Browser-based attacks on the console | Bearer tokens (no cookies, so no CSRF), explicit CORS origins, security headers, HSTS in production |

## Residual risk

- A database administrator who also holds `DOW_AUDIT_HMAC_KEY` can rewrite the audit chain. Keep the key in a secret
  manager the database administrators cannot read, and copy the chain head (`audit-verify` prints it) somewhere
  append-only, such as your SIEM.
- The TOTP secret is stored in the operator table; someone with read access to the database can generate codes, but
  still needs the password.
- No SSO (OIDC/SAML) yet; accounts are managed in the gateway.
- No external penetration test yet.
