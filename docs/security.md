# Security

This page describes the controls the product implements and their limits. It is not a formal security audit or a
certification; none has been done.

## What it protects against

Spending abuse of LLM APIs: stolen or leaked keys, runaway and looping agents, retry storms, fan-out of sub-agents,
prompts that maximise output or hidden reasoning, and parameters or tools whose cost the caller cannot see. The
mechanisms are the pre-request worst-case reservation, the budget scopes and windows, and the interventions
([interventions](interventions.md)). It is not a content filter and does not detect prompt injection.

## Controls

| Area | Control |
|---|---|
| Provider key | Held only by the gateway; applications get revocable per-project keys. Never logged, never in responses or evidence. |
| API keys | SHA-256 hashes only; per-key budgets, rate limit and kill switch. |
| Operators | scrypt passwords (12+ characters), hashed session tokens, roles checked on every request, 5-failure lockout, per-address login rate limit, every action audited with the authenticated identity. |
| Fail closed | Database, pricing or internal errors refuse the request (503) before the provider is called; unknown settlement is charged at the worst case. See [ledger](ledger.md#failure-behaviour-fail-closed-unless-stated). |
| HTTP | Security headers on every response (`X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cross-Origin-Opener-Policy`, `Permissions-Policy`, `Content-Security-Policy`, `Cache-Control: no-store` on admin and `/v1/dow`, HSTS in production); request ids; body size limits (413/411); opaque 500s with no stack traces; no server header. |
| CORS | Off unless origins are listed; `*` refused; https only in production. |
| Logs | Credentials redacted (API keys, bearer tokens, `key=` parameters); JSON in production. |
| Data minimisation | Prompts and completions are never stored or exported. |
| Legacy code | The unauthenticated hackathon dashboard API is off by default and refused in production. |
| Container | Non-root, read-only root filesystem, no capabilities, `no-new-privileges`, no secrets in the image. |
| Evidence | Hashed, reproducible packages; see the limits below. |

Regression tests for these controls: `backend/tests/test_release_hardening.py` and the `test_db_down_*`,
`test_operators*` and `test_phase4_evidence*` tests.

## Limits

- No OIDC/SSO, MFA or per-project operator scoping.
- Evidence hashes detect changes after export; they do not prove authenticity. Sign the manifest hash or store it
  append-only if you need that.
- Input tokens are estimated without a tokenizer (rounded up). A provider that bills more than the reservation is
  recorded as overage and stops later requests, but not that one request.
- Kill switches are checked every second during a stream, so up to about 1 s of output after a kill is billed.
- The login rate limit is per process; with several replicas, put a rate limit on the reverse proxy too.
- Tool costs incurred outside the LLM call (search, TTS) are not seen by the gateway.

## Reporting

Report vulnerabilities privately to the maintainers rather than in a public issue.
