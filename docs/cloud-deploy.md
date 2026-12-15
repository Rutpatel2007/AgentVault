# Deploy to the cloud (Render + Neon, free)

This puts AgentVault on the internet at `https://<name>.onrender.com`, with HTTPS, a managed PostgreSQL database and
the console, so other people can try it without your computer being on. It costs nothing on the free plans and takes
about 20 minutes. Everything runs from the same Docker image as the [single-server setup](production.md).

| Piece | Service | Free plan (checked December 2026) |
|---|---|---|
| Web service (gateway, console, Security Lab) | [Render](https://render.com/docs/free) | 512 MB RAM, 0.1 CPU, HTTPS on `*.onrender.com`, 750 instance hours a month. Sleeps after 15 minutes without traffic; the next visit waits about a minute while it wakes. |
| PostgreSQL | [Neon](https://neon.com/docs/introduction/free-plan) | 1 GB storage, 100 compute hours a month per project, suspends after 5 idle minutes and resumes on the next query. Does not expire. |

Why not Render's own free Postgres: it is deleted 30 days after creation. Neon's free database stays.

**What the free plan is not:** it is for trials and demos. A sleeping instance pauses the reconciler, so a
reservation left open when it fell asleep is charged when it wakes (the same fail-closed rule as always, just later).
For real agent traffic, switch the service to Render's `starter` plan (about $7 a month, always on) and Neon to a paid
plan with backups; nothing else changes.

## What you need

- A GitHub account with access to this repository.
- About 20 minutes.
- Optional: a Gemini API key, if visitors should make real model calls. Without one, everything works with the
  built-in mock provider (the Security Lab and mock-mode projects), and no one can spend money through it.

## 1. Create the database (Neon)

1. Sign up at [neon.com](https://neon.com) with GitHub.
2. Create a project: name `agentvault`, PostgreSQL 16 or later, region **AWS US West 2 (Oregon)** (the same area as the
   Render service in `render.yaml`; if you change one, change the other).
3. On the project dashboard, click **Connect**. Turn **Connection pooling off** (the gateway keeps its own small
   pool; the direct host is the one without `-pooler` in its name). Copy the connection string. It looks like:

   ```
   postgresql://neondb_owner:PASSWORD@ep-xxxx-yyyy.us-west-2.aws.neon.tech/neondb?sslmode=require&channel_binding=require
   ```

   Keep it secret: it contains the database password.

## 2. Create the web service (Render)

1. Sign up at [render.com](https://render.com) with GitHub, and allow Render to read the AgentVault repository.
2. Click **New > Blueprint**, pick the AgentVault repository and the `main` branch. Render reads `render.yaml`.
3. It asks for the values marked `sync: false`:
   - `DATABASE_URL`: paste the Neon connection string.
   - `GEMINI_API_KEY`: your key, or leave it empty for mock mode only.
4. Click **Apply**. Render builds the image (about 5 minutes the first time) and starts it. The service is live when
   its status is **Live** and the health check `/health/ready` passes. Its address is shown at the top of the
   service page, for example `https://agentvault.onrender.com` (Render adds a suffix if the name is taken).

The first start creates the database tables and the first admin account, `admin`.

## 3. Check it from the outside

On any computer with Python:

```bash
python backend/tools/check_deployment.py https://agentvault.onrender.com
```

It checks HTTPS, the database and schema, the security headers, that `/docs`, `/openapi.json` and `/metrics` are not
public, that the gateway refuses requests without a key, and that the console and the Security Lab are served. It is
read-only and makes no model calls. Every line should say PASS.

## 4. First sign-in

1. In Render, open the service, then **Environment**, and reveal `DOW_BOOTSTRAP_ADMIN_PASSWORD`.
2. Open `https://<your address>/dashboard` and sign in as `admin` with that password. You are asked to set up an
   authenticator app (Google Authenticator, Microsoft Authenticator, 1Password...) before anything else.
3. Back in Render, **delete** `DOW_BOOTSTRAP_ADMIN_PASSWORD` and save. Render restarts the service; the admin account
   stays (it is in the database). The variable is only read when no operator exists yet.
4. Do not change or delete `DOW_AUDIT_HMAC_KEY`: it signs the audit chain, and older entries stop verifying if it
   changes.

## 5. Let other people try it

For each person, in the console open **Settings > Operators > Add operator**, choose a role, and send them their
user name and password privately. They set up their own authenticator app at the first sign-in.

- `viewer`: reads budgets, usage, requests, traces, approvals and the audit log; changes nothing.
- `operator`: viewer, plus runs Security Lab scenarios, decides approvals, kills or reactivates budgets and revokes keys.
- `admin`: operator, plus creates projects, keys and budget limits and manages operators. Keep this for yourself.
- Limit an account to some projects if it should not see the others (project-scoped accounts cannot open the
  Security Lab or the cross-project pages).

A safe demo with no provider key at all: create a project with **Built-in mock provider** (Projects > New project),
create an API key for it (admin), and point any OpenAI-compatible client at `https://<your address>/v1` with that key. The
Security Lab (`/lab`) runs every attack scenario against the mock provider too.

If you add a Gemini key, every request still goes through the project budgets, but the spend is real: give each
provider-mode project a small budget, and keep provider-mode projects for operators you trust.

## Updating

Every push to `main` redeploys automatically (`autoDeployTrigger: commit`); the new version migrates the database at
startup. To turn that off, set **Settings > Auto-Deploy** to Off and use **Manual Deploy**.

## Your own domain (optional)

Render's `*.onrender.com` address already has HTTPS. To use your own name, buy a domain from any registrar, then in
Render open **Settings > Custom Domains > Add**, enter for example `agentvault.example.com`, and create the DNS record
Render shows (a `CNAME` to `<name>.onrender.com`). Render issues the certificate itself. Set `DOW_PUBLIC_URL` to the new
address so notification links use it.

## Backups

Neon's free plan keeps a short restore window (point-in-time restore of recent changes). For a copy you control, run
from any computer with the PostgreSQL client tools:

```bash
pg_dump "postgresql://...neon.tech/neondb?sslmode=require" -Fc > agentvault-$(date +%F).dump
```

Restore it as described in [deployment](deployment.md#backup-and-restore).

## Settings in `render.yaml`, and why

| Variable | Value | Why |
|---|---|---|
| `PORT` | `8000` | The port the image listens on; Render routes to it. |
| `DOW_ENV` | `production` | Strict startup checks, MFA, HSTS, `/docs` off, JSON logs. |
| `DOW_AUTO_MIGRATE` | `1` | One instance and no pre-deploy step on the free plan, so it migrates at startup. With several instances, migrate in a pre-deploy command and set `0`. |
| `DOW_TRUST_PROXY_HEADERS` / `DOW_TRUSTED_PROXY_HOPS` | `1` / `1` | The login rate limit uses the address Render's proxy appended to `X-Forwarded-For`, never one the client sent. |
| `DOW_DB_POOL_SIZE` / `DOW_DB_MAX_OVERFLOW` | `3` / `2` | At most 5 database connections, well inside Neon's free limit. |
| `DOW_BOOTSTRAP_ADMIN_PASSWORD` | generated | Read it once, sign in, then delete it. |
| `DOW_AUDIT_HMAC_KEY` | generated | Keys the audit chain. Never change it. |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Priced and live-validated; new keys cannot call `gemini-2.5-flash-lite`. |

`DOW_PUBLIC_URL` defaults to Render's `RENDER_EXTERNAL_URL`, and the commit recorded in evidence packages to
`RENDER_GIT_COMMIT`, so neither needs setting.

## Troubleshooting

| What you see | Cause | Fix |
|---|---|---|
| Deploy fails, log says `DATABASE_URL is required in production` | The variable is empty | Paste the Neon string under Environment. |
| Log says `connection ... failed` or `SSL` | Wrong string, or the pooled host | Copy the string again with pooling off; keep `?sslmode=require`. |
| The first page takes about a minute | The free instance was asleep | Normal on the free plan. `starter` never sleeps. |
| `429` on sign-in | Login rate limit (10 a minute per address) or the 5-failure lockout | Wait a minute (or 15 for a locked account). |
| `503 upstream_not_configured` | A provider-mode project without `GEMINI_API_KEY` | Add the key under Environment, or use a mock-mode project. |
| Service suspended near the end of the month | The 750 free instance hours ran out | Wait for the next month, or move to `starter`. |
