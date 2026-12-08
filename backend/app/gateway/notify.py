"""Notifications: tell people when the firewall acts, by Slack or a signed webhook.

Events (each channel can subscribe to a subset):
  approval.requested  an agent is held until an operator approves more budget (one per approval)
  run.held            the Digital Twin found no admissible plan; the run waits for an operator
  request.blocked     a request was refused (budget, request cap, kill switch, ...)
  request.throttled   a key hit its per-minute request rate
  budget.warning      a budget passed its warn_at_pct threshold
  request.overage     the provider billed more than the reserved worst case
  test                sent by POST /admin/notifications/channels/{id}/test

Delivery is an outbox: the request path only inserts a row (and never fails a request because of it); a background
loop on every replica claims rows and POSTs them, retrying with backoff (30 s, 2 min, 10 min, 30 min, 2 h) and then
giving up. Repeated events are collapsed: one row per channel, event, code and scope in each DOW_NOTIFY_DEDUPE_S
window (15 min), so a runaway agent produces one alert, not thousands.

Webhook requests carry X-DoW-Signature: sha256=HMAC-SHA256(secret, "<X-DoW-Timestamp>.<body>"), so the receiver can
check they came from this gateway and are fresh. Channel URLs are secrets (a Slack webhook URL is a credential):
the API shows only their host, and they are never logged. Destinations on loopback, link-local (cloud metadata) or
private addresses are refused unless DOW_NOTIFY_ALLOW_PRIVATE_NETWORKS=1."""
import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import socket
import time
from datetime import timedelta
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import httpx
from sqlalchemy import and_, delete, or_, select, update

from app.gateway import metrics
from app.gateway.config import get_settings
from app.gateway.db import notification_channels, notifications, projects
from app.gateway.ledger import ledger, new_id, utcnow

logger = logging.getLogger("dow.gateway")

EVENTS = ("approval.requested", "run.held", "request.blocked", "request.throttled", "budget.warning",
          "request.overage", "test")
DEFAULT_EVENTS = ("approval.requested", "run.held", "request.blocked", "budget.warning", "request.overage")
KINDS = ("webhook", "slack")
BACKOFF_S = (30, 120, 600, 1800, 7200)
MAX_ATTEMPTS = len(BACKOFF_S) + 1
SEVERITY = {"approval.requested": "action_required", "run.held": "action_required", "request.blocked": "warning",
            "request.throttled": "info", "budget.warning": "warning", "request.overage": "warning", "test": "info"}
_CACHE: Dict[str, Any] = {"at": 0.0, "rows": []}


class ChannelError(ValueError):
    pass


# ---------------------------------------------------------------------------------------------- channels
def _host(url: str) -> str:
    return urlparse(url).hostname or ""


def view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": row["id"], "name": row["name"], "kind": row["kind"], "project_id": row["project_id"],
            "events": row["events"], "enabled": row["enabled"], "destination_host": _host(row["url"]),
            "signed": bool(row.get("secret")), "created_at": row["created_at"]}


def _validate_url(url: str) -> None:
    p = urlparse(url)
    if p.scheme not in ("https", "http") or not p.hostname:
        raise ChannelError("url must be an http(s) URL")
    if p.scheme != "https" and get_settings().production:
        raise ChannelError("url must use https in production")
    if p.username or p.password:
        raise ChannelError("url must not contain credentials")


def create_channel(name: str, kind: str, url: str, project_id: Optional[str], events: Optional[List[str]],
                   created_by: str) -> Dict[str, Any]:
    if kind not in KINDS:
        raise ChannelError(f"kind must be one of {', '.join(KINDS)}")
    _validate_url(url)
    evs = list(dict.fromkeys(events or DEFAULT_EVENTS))
    bad = [e for e in evs if e not in EVENTS]
    if bad:
        raise ChannelError(f"unknown events: {', '.join(bad)}")
    row = {"id": new_id("nch"), "name": name, "kind": kind, "url": url, "project_id": project_id, "events": evs,
           "enabled": True, "secret": secrets.token_urlsafe(32) if kind == "webhook" else None,
           "created_by": created_by, "created_at": utcnow()}
    with ledger.engine.begin() as conn:
        if project_id and not conn.execute(select(projects.c.id).where(projects.c.id == project_id)).first():
            raise ChannelError("project not found")
        conn.execute(notification_channels.insert().values(**row))
    _CACHE["at"] = 0.0
    out = view(row)
    if row["secret"]:
        out["signing_secret"] = row["secret"]  # shown once, like an API key
    return out


def list_channels() -> List[Dict[str, Any]]:
    with ledger.engine.connect() as conn:
        rows = conn.execute(select(notification_channels).order_by(notification_channels.c.created_at)).mappings()
        return [dict(r) for r in rows]


def get_channel(channel_id: str) -> Optional[Dict[str, Any]]:
    with ledger.engine.connect() as conn:
        r = conn.execute(select(notification_channels).where(notification_channels.c.id == channel_id)).mappings().first()
        return dict(r) if r else None


def update_channel(channel_id: str, enabled: Optional[bool] = None, events: Optional[List[str]] = None) -> Dict[str, Any]:
    values: Dict[str, Any] = {}
    if enabled is not None:
        values["enabled"] = enabled
    if events is not None:
        bad = [e for e in events if e not in EVENTS]
        if bad or not events:
            raise ChannelError(f"unknown events: {', '.join(bad)}" if bad else "events must not be empty")
        values["events"] = list(dict.fromkeys(events))
    with ledger.engine.begin() as conn:
        if values:
            conn.execute(update(notification_channels).where(notification_channels.c.id == channel_id).values(**values))
    _CACHE["at"] = 0.0
    row = get_channel(channel_id)
    if not row:
        raise KeyError(channel_id)
    return view(row)


def delete_channel(channel_id: str) -> bool:
    with ledger.engine.begin() as conn:
        conn.execute(delete(notifications).where(notifications.c.channel_id == channel_id))
        n = conn.execute(delete(notification_channels).where(notification_channels.c.id == channel_id)).rowcount
    _CACHE["at"] = 0.0
    return bool(n)


def _channels() -> List[Dict[str, Any]]:
    """Enabled channels, cached for 10 s per process so the request path does not query them every time."""
    if time.monotonic() - _CACHE["at"] > 10:
        _CACHE["rows"] = [r for r in list_channels() if r["enabled"]]
        _CACHE["at"] = time.monotonic()
    return _CACHE["rows"]


# ---------------------------------------------------------------------------------------------- enqueue
def emit(event: str, project: Dict[str, Any], summary: str, details: Dict[str, Any], dedupe: str) -> int:
    """Queues one notification per subscribed channel. Never raises; returns how many were queued."""
    try:
        targets = [c for c in _channels() if event in c["events"] and c["project_id"] in (None, project["id"])]
        if not targets:
            return 0
        now = utcnow()
        window = int(now.timestamp()) // max(1, get_settings().notify_dedupe_s)
        payload = {"type": event, "severity": SEVERITY.get(event, "info"), "summary": summary,
                   "project": {"id": project["id"], "name": project.get("name")}, "details": details,
                   "occurred_at": now.isoformat()}
        public = get_settings().public_url
        if public:
            payload["console_url"] = public.rstrip("/") + "/lab"
        queued = 0
        with ledger.engine.begin() as conn:
            for c in targets:
                key = hashlib.sha256(f"{c['id']}|{event}|{dedupe}|{window}".encode()).hexdigest()[:40]
                exists = conn.execute(select(notifications.c.id).where(notifications.c.dedupe_key == key)).first()
                if exists:
                    continue
                conn.execute(notifications.insert().values(
                    id=new_id("ntf"), channel_id=c["id"], project_id=project["id"], event=event, dedupe_key=key,
                    payload=payload, status="pending", attempts=0, next_attempt_at=now, created_at=now))
                queued += 1
        return queued
    except Exception:  # noqa: BLE001  a notification must never break or slow down the decision it reports
        logger.warning("Could not queue a %s notification", event, exc_info=True)
        return 0


def _scope_key(detail: Optional[Dict[str, Any]]) -> str:
    s = (detail or {}).get("scope") or {}
    return f"{s.get('type')}:{s.get('key')}:{s.get('period')}"


def on_decision(a: Any, project: Dict[str, Any]) -> None:
    """Called after authorization: refusals, holds and budget warnings."""
    first = a.details[0] if a.details else {}
    base = {"request_id": a.request_id, "action": a.action, "code": a.error_code, "scope": first.get("scope"),
            "observed": first.get("observed"), "policy": first.get("policy"), "model": a.model}
    if not a.allowed:
        msg = "; ".join(a.reasons)[:500]
        if a.approval_id:
            emit("approval.requested", project, f"Approval needed in {project.get('name')}: {msg}",
                 {**base, "approval_id": a.approval_id}, dedupe=a.approval_id)
        elif a.action == "HOLD":
            emit("run.held", project, f"Run held in {project.get('name')}: {msg}", base,
                 dedupe=f"{a.error_code}:{_scope_key(first)}")
        elif a.action == "THROTTLE":
            emit("request.throttled", project, f"Rate limited in {project.get('name')}: {msg}", base,
                 dedupe=f"{a.error_code}:{_scope_key(first)}")
        else:
            emit("request.blocked", project, f"Blocked in {project.get('name')}: {msg}", base,
                 dedupe=f"{a.error_code}:{_scope_key(first)}")
        return
    for d in a.details:
        if d.get("code") == "budget_warning":
            emit("budget.warning", project, f"{project.get('name')}: {d['message']}",
                 {**base, "code": "budget_warning", "scope": d.get("scope"), "observed": d.get("observed"),
                  "policy": d.get("policy")}, dedupe=_scope_key(d))


def on_overage(a: Any, project: Dict[str, Any], overage_micros: int) -> None:
    from app.gateway import metering
    emit("request.overage", project,
         f"{project.get('name')}: request {a.request_id} cost ${metering.usd(overage_micros):.6f} more than its "
         f"reservation", {"request_id": a.request_id, "model": a.model, "overage_usd": metering.usd(overage_micros),
                          "reserved_usd": metering.usd(a.reserved_micros)}, dedupe=f"overage:{a.model}")


def on_run_held(project: Dict[str, Any], run_id: str, reason: str) -> None:
    emit("run.held", project, f"Run '{run_id}' held in {project.get('name')}: {reason}"[:600],
         {"run_id": run_id, "code": "no_admissible_plan", "scope": {"type": "run", "key": run_id, "period": "total"}},
         dedupe=f"no_admissible_plan:{run_id}")


# ---------------------------------------------------------------------------------------------- delivery
def _destination_allowed(url: str) -> bool:
    if get_settings().notify_allow_private_networks:
        return True
    host = urlparse(url).hostname or ""
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_loopback or ip.is_link_local or ip.is_private or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            return False
    return True


def _slack_body(p: Dict[str, Any]) -> Dict[str, Any]:
    icon = {"action_required": ":raising_hand:", "warning": ":warning:"}.get(p["severity"], ":information_source:")
    lines = [f"{icon} *{p['summary']}*"]
    d = p.get("details") or {}
    facts = [f"{k}: `{d[k]}`" for k in ("code", "request_id", "approval_id", "run_id", "model") if d.get(k)]
    if facts:
        lines.append(" · ".join(facts))
    if p.get("console_url"):
        lines.append(f"<{p['console_url']}|Open the console>")
    return {"text": "\n".join(lines)}


def sign(secret: str, timestamp: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def deliver(channel: Dict[str, Any], row: Dict[str, Any], client: httpx.Client) -> Optional[str]:
    """POSTs one notification. Returns None on success, else a short error (never the URL)."""
    if not _destination_allowed(channel["url"]):
        return "destination_not_allowed"
    payload = {"id": row["id"], **row["payload"]}
    body = json.dumps(_slack_body(payload) if channel["kind"] == "slack" else payload, separators=(",", ":"),
                      default=str).encode()
    ts = str(int(time.time()))
    headers = {"Content-Type": "application/json", "User-Agent": "denial-of-wallet-notifier",
               "X-DoW-Event": row["event"], "X-DoW-Delivery": row["id"], "X-DoW-Timestamp": ts}
    if channel.get("secret"):
        headers["X-DoW-Signature"] = sign(channel["secret"], ts, body)
    try:
        r = client.post(channel["url"], content=body, headers=headers)
    except httpx.HTTPError as exc:
        return exc.__class__.__name__
    return None if 200 <= r.status_code < 300 else f"http_{r.status_code}"


def dispatch_once(batch: int = 50, client: Optional[httpx.Client] = None) -> Dict[str, int]:
    """Claims due notifications (safe with several replicas) and delivers them."""
    now = utcnow()
    stale = now - timedelta(minutes=2)
    counts = {"delivered": 0, "retry": 0, "failed": 0}
    with ledger.engine.connect() as conn:
        due = conn.execute(select(notifications).where(or_(
            and_(notifications.c.status == "pending", notifications.c.next_attempt_at <= now),
            and_(notifications.c.status == "sending", notifications.c.claimed_at < stale))
        ).order_by(notifications.c.created_at).limit(batch)).mappings().all()
    if not due:
        return counts
    own = client or httpx.Client(timeout=5.0, follow_redirects=False)
    try:
        for row in due:
            token = secrets.token_hex(8)
            with ledger.engine.begin() as conn:
                claimed = conn.execute(update(notifications).where(and_(
                    notifications.c.id == row["id"], notifications.c.status == row["status"],
                    or_(notifications.c.claim.is_(None), notifications.c.claim == row["claim"]))
                ).values(status="sending", claim=token, claimed_at=utcnow())).rowcount
            if not claimed:
                continue  # another replica took it
            channel = get_channel(row["channel_id"])
            err = "channel_deleted" if not channel else ("channel_disabled" if not channel["enabled"] else
                                                         deliver(channel, dict(row), own))
            attempts = row["attempts"] + 1
            if err is None:
                values = {"status": "delivered", "attempts": attempts, "delivered_at": utcnow(), "last_error": None}
                counts["delivered"] += 1
            elif attempts >= MAX_ATTEMPTS or err in ("channel_deleted", "channel_disabled"):
                values = {"status": "failed", "attempts": attempts, "last_error": err}
                counts["failed"] += 1
            else:
                values = {"status": "pending", "attempts": attempts, "last_error": err,
                          "next_attempt_at": utcnow() + timedelta(seconds=BACKOFF_S[attempts - 1])}
                counts["retry"] += 1
            with ledger.engine.begin() as conn:
                conn.execute(update(notifications).where(and_(notifications.c.id == row["id"],
                                                              notifications.c.claim == token)).values(**values))
            outcome = "delivered" if err is None else ("failed" if values["status"] == "failed" else "retry")
            metrics.inc("dow_notifications_total", outcome=outcome, event=row["event"])
    finally:
        if client is None:
            own.close()
    return counts


def recent(limit: int = 100, channel_id: Optional[str] = None) -> List[Dict[str, Any]]:
    q = select(notifications.c.id, notifications.c.channel_id, notifications.c.project_id, notifications.c.event,
               notifications.c.status, notifications.c.attempts, notifications.c.last_error,
               notifications.c.created_at, notifications.c.delivered_at)
    if channel_id:
        q = q.where(notifications.c.channel_id == channel_id)
    with ledger.engine.connect() as conn:
        return [dict(r) for r in conn.execute(q.order_by(notifications.c.created_at.desc()).limit(limit)).mappings()]


def send_test(channel_id: str) -> Dict[str, Any]:
    ch = get_channel(channel_id)
    if not ch:
        raise KeyError(channel_id)
    now = utcnow()
    row = {"id": new_id("ntf"), "event": "test", "payload": {"type": "test", "severity": "info", "summary": f"Test notification for channel '{ch['name']}'",
                       "project": {"id": ch["project_id"], "name": None}, "details": {}, "occurred_at": now.isoformat()}}
    with httpx.Client(timeout=5.0, follow_redirects=False) as client:
        err = deliver(ch, row, client)
    return {"delivered": err is None, "error": err}
