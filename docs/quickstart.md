# Quickstart

This gets you from a fresh checkout to a request that the gateway authorizes, reserves, forwards and settles. It
uses a **mock-mode project**, so no provider key is needed and nothing is billed. You need Docker with Compose v2.

## 1. Start the stack

```bash
cp deploy/env.development.example .env      # development settings; .env is never committed
docker compose up -d --build                # db -> migrate -> gateway
docker compose ps                           # gateway should become "healthy"
curl -s http://127.0.0.1:8000/health/ready  # {"status": "ready", ...}
```

The development file creates a first admin account (`admin` / `dev-admin-change-me`) at startup. Change the
password before you expose the gateway anywhere.

## 2. Create a mock project and an API key

```bash
docker compose exec gateway python -m app.gateway.cli create-project \
    --name demo --budget-usd 1 --mock --with-key
```

The output contains `"api_key": "dow_sk_..."`. It is shown once. Keep it in an environment variable:

```bash
export DOW_API_KEY=dow_sk_...
export DOW_BASE_URL=http://127.0.0.1:8000
```

`--mock` sets `provider_mode=mock` permanently for this project: its requests go to the gateway's built-in mock
provider, whatever upstream is configured. Everything else (authentication, policy, reservation, settlement, ledger)
is the real code path.

## 3. Send a request

```bash
curl -s -i $DOW_BASE_URL/v1/chat/completions \
  -H "Authorization: Bearer $DOW_API_KEY" -H "Content-Type: application/json" \
  -d '{"model": "gemini-2.5-flash-lite", "max_tokens": 50, "messages": [{"role": "user", "content": "hello"}]}'
```

You get `200 OK` with headers such as `X-DoW-Action: ALLOW`, `X-DoW-Reserved-USD` (the worst case reserved before
forwarding) and `X-DoW-Actual-USD` (what was settled). The body is a normal OpenAI chat completion.

Or with the Python SDK:

```bash
pip install -e "sdk/python[openai]"
python sdk/python/examples/simple_app.py
```

Every example prints `provenance: MOCK_PROVIDER` on a mock project.

## 4. Watch it in the Security Lab

Open <http://127.0.0.1:8000/lab>, sign in as `admin`, and the request appears in the Gateway Monitor with its
decision, reservation, settlement and lifecycle trace. The Attack Lab runs the built-in scenarios on their own mock
projects.

## 5. See an intervention

```bash
curl -s -i $DOW_BASE_URL/v1/chat/completions -H "Authorization: Bearer $DOW_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model": "gemini-2.5-flash-lite", "max_tokens": 200000, "messages": [{"role": "user", "content": "x"}]}' \
  | grep -i "^x-dow"
```

`max_tokens` above the project cap (4,096 by default) is never forwarded as asked: the response carries
`X-DoW-Intervention: max_tokens_capped_by_policy` and `X-DoW-Max-Output-Tokens: 4096`, and the reservation is the
worst case at 4,096 output tokens. Run `python sdk/python/examples/budget_exhaustion.py` to drive a project to its
limit and see the `budget_exceeded` refusal, which never reaches the provider.

## Next

- Use a real provider: put your key in `GEMINI_API_KEY` in `.env`, restart, and create a project **without**
  `--mock`. Run the [live validation harness](live-validation.md) first; it spends at most $0.05.
- [Configuration](configuration.md), [budget policies](budget-policies.md), [deployment](deployment.md).
