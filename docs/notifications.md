# Notifications

The gateway can tell people when it acts: an agent waiting for approval, a run held by the Digital Twin, a blocked
agent, a budget past its warning threshold, or a provider bill above the reserved worst case. Send them to Slack or
to any HTTPS endpoint (PagerDuty Events, Opsgenie, Microsoft Teams workflows, your own service).

## Events

| Event | When | Collapsed by |
|---|---|---|
| `approval.requested` | A request was held until an operator approves more budget | approval (one per approval) |
| `run.held` | The Digital Twin found no admissible plan; the run waits for an operator | code and run |
| `request.blocked` | A request was refused (budget, request cap, kill switch, model not allowed, ...) | code and budget scope |
| `request.throttled` | A key used up its per-minute request rate (off by default) | code and scope |
| `budget.warning` | A budget passed the project's `warn_at_pct` | budget scope |
| `request.overage` | The provider billed more than the reserved worst case | model |
| `test` | Sent by the console's "Send test" button | |

Repeats are collapsed per channel: one notification for each event, code and scope in each 15-minute window
(`DOW_NOTIFY_DEDUPE_S`). A runaway agent that hits its limit ten thousand times produces one alert.

## Add a channel

In the console (`/lab`, **Notifications**, admins only), or with the API:

```bash
curl -X POST https://dow.example.com/admin/notifications/channels \
  -H "Authorization: Bearer $DOW_SESSION" -H "Content-Type: application/json" \
  -d '{"name": "ops-alerts", "kind": "slack", "url": "https://hooks.slack.com/services/...",
       "events": ["approval.requested", "run.held", "request.blocked", "budget.warning", "request.overage"]}'
```

- `kind`: `slack` (a Slack incoming webhook) or `webhook` (JSON, signed).
- `project_id`: only that project's events. Leave it out for every project.
- `events`: the default is every event except `request.throttled`.

The response of a `webhook` channel includes `signing_secret`. It is shown once, like an API key. The channel URL is
treated as a secret: the API and the console show only its host, and it is never logged. Creating, changing and
deleting channels is recorded in the audit log.

Other endpoints: `GET /admin/notifications/channels`, `PATCH .../{id}` (`enabled`, `events`), `DELETE .../{id}`,
`POST .../{id}/test`, and `GET /admin/notifications` (recent deliveries with status and last error, never the body).

## Webhook format

```json
{
  "id": "ntf_...",
  "type": "request.blocked",
  "severity": "warning",
  "summary": "Blocked in research-agents: Budget for run 'r-42' would be exceeded ...",
  "project": {"id": "prj_...", "name": "research-agents"},
  "details": {"request_id": "req_...", "action": "BLOCK", "code": "budget_exceeded",
              "scope": {"type": "run", "key": "r-42", "period": "total"},
              "observed": {"spent_usd": 4.98, "this_request_usd": 0.05}, "policy": {"limit_usd": 5.0}},
  "occurred_at": "2026-12-09T10:15:02.120Z",
  "console_url": "https://dow.example.com/lab"
}
```

`severity` is `action_required` (approvals and held runs), `warning` or `info`. `console_url` is present when
`DOW_PUBLIC_URL` is set. Bodies carry no prompt text and no keys.

Headers: `X-DoW-Event`, `X-DoW-Delivery` (the `id`, for de-duplication), `X-DoW-Timestamp` (Unix seconds) and
`X-DoW-Signature: sha256=<hex>`, the HMAC-SHA256 of `<timestamp>.<raw body>` with the signing secret. Verify it, and
reject timestamps older than five minutes:

```python
import hashlib, hmac, time

def verify(secret: str, headers, body: bytes) -> bool:
    ts = headers["X-DoW-Timestamp"]
    if abs(time.time() - int(ts)) > 300:
        return False
    expected = "sha256=" + hmac.new(secret.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, headers["X-DoW-Signature"])
```

## Delivery

Deciding a request never waits for a notification. The request path only writes the notification to an outbox
table. A dispatcher on every replica (every `DOW_NOTIFY_INTERVAL_S`, 5 s) claims due rows and POSTs them with a 5 s
timeout and no redirects. A row is claimed atomically, so with several replicas each notification is sent once; a
claim left by a crashed replica is retried after 2 minutes. A 2xx answer counts as delivered. Anything else is
retried after 30 s, 2 min, 10 min, 30 min and 2 h, then marked `failed`. `dow_notifications_total{outcome}` in
[metrics](operations.md#monitoring) counts deliveries, retries and failures.

Delivery is at least once: a receiver that answers too slowly can see the same `X-DoW-Delivery` twice, so use it to
de-duplicate.

## Destinations

URLs must be `https` in production and contain no credentials. Destinations that resolve to loopback, link-local
(including the cloud metadata address 169.254.169.254), private, reserved or multicast addresses are refused. This
stops a channel from being used to reach internal services. For an internal receiver, set
`DOW_NOTIFY_ALLOW_PRIVATE_NETWORKS=1`.

| Variable | Default | |
|---|---|---|
| `DOW_PUBLIC_URL` | unset | Base URL for `console_url` links |
| `DOW_NOTIFY_INTERVAL_S` | `5` | Dispatcher period |
| `DOW_NOTIFY_DEDUPE_S` | `900` | Window in which repeats are collapsed |
| `DOW_NOTIFY_ALLOW_PRIVATE_NETWORKS` | `0` | Allow private, loopback and link-local destinations |
