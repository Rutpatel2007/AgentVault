# Authentication

There are two kinds of identity: **project API keys** for application traffic, and **operator accounts** for people
using the admin API and the Security Lab.

## Project API keys

- Format `dow_sk_...`, sent as `Authorization: Bearer` (the OpenAI SDK's `api_key`). Shown once when issued.
- Stored only as a SHA-256 hash. The evidence records a fingerprint (first 16 hex characters of the hash), never the
  key.
- Issue: `POST /admin/projects/{id}/keys` (admin) or `cli create-key`. Revoke: `DELETE /admin/keys/{id}` (operator);
  revocation takes effect on the next request.
- A key can only read its own project's data through `/v1/dow/*` (requests, runs, approvals, budget). Another
  project's ids return 404.
- Each key has its own budget rows (`scope_type=key`), so a leaked key can be killed or capped without touching the
  project's other keys: `PUT /admin/projects/{id}/budgets` with `scope_type: key`, `scope_key: key_...`.

The provider key (`GEMINI_API_KEY`) is never given to applications: they hold a DoW key, and only the gateway holds
the provider key.

## Operator accounts

Each person gets an operator account (`viewer`, `operator` or `admin`). `POST /admin/login` with username and
password returns a session token (`dow_op_...`, valid `DOW_OPERATOR_SESSION_TTL_S`, default 8 h); send it as
`Authorization: Bearer`. `POST /admin/logout` ends it, `GET /admin/me` shows who you are.

| Role | May |
| --- | --- |
| viewer | read budgets, usage, requests and traces, approvals, audit, reconciliation, prediction accuracy |
| operator | viewer + approve/reject, kill or reactivate a budget, revoke a key, run the reconciler |
| admin | operator + create/change projects and policy, create keys, change budget limits, correct charges, manage operators (`GET/POST /admin/operators`, `PATCH /admin/operators/{id}`) |

- Passwords: scrypt (N=2^14, r=8, p=1), at least 12 characters. Session tokens are stored as SHA-256 only.
- Five failed logins lock the account for 15 minutes; failures and logins are audited. Unknown usernames take the
  same hashing time as known ones.
- Roles are read on every request: a role change, a disabled account or a password reset takes effect at once
  (disabling and resetting end the account's sessions). An admin cannot demote or disable themselves.
- A refusal for insufficient role is a 403 and is audited as `auth.denied`.
- Every audit record stores `actor`, `actor_id`, `actor_role` and `auth_method` (`session`, `bootstrap_token`,
  `local_cli`). `X-DoW-Actor` is ignored.
- `DOW_ADMIN_TOKEN` (optional) is a shared bootstrap / break-glass admin, recorded as `bootstrap-admin`, never as
  a person. Use it to create the first operators, then unset it. Or create the first admin with
  `python -m app.gateway.cli create-operator --username alice --role admin` (password from
  `DOW_NEW_OPERATOR_PASSWORD` or a prompt). The CLI needs the database credentials, so its changes are audited as
  `cli:<name>` with `auth_method=local_cli` (the name is asserted).
- Not implemented: OIDC/SSO, MFA, per-project operator scoping (an operator's role applies to every project).
  The `Actor` type in `operators.py` is where an OIDC login would plug in after verifying the ID token.

The first admin can also be created at startup from `DOW_BOOTSTRAP_ADMIN_USERNAME` and `DOW_BOOTSTRAP_ADMIN_PASSWORD`:
the account is created only if no operator exists yet, and is audited. Remove the password from the environment
afterwards.

Logins are rate limited per client address (`DOW_LOGIN_RATE_PER_MIN`, default 10 per minute, 429 above it) in addition
to the per-account lockout.
