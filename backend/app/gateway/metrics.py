"""Prometheus metrics: GET /metrics, in the Prometheus text exposition format (version 0.0.4).

Disabled (404) unless DOW_METRICS_TOKEN (or DOW_METRICS_TOKEN_FILE) is set; the scraper then sends
`Authorization: Bearer <token>`. Metrics carry no prompt content, no keys and no project names: labels are fixed
enumerations (decision action, error code, outcome), so cardinality stays bounded.

Counters and histograms are per process (each replica is scraped separately; sum them in queries). Gauges about
shared state (held reservations, pending approvals, the audit chain head) are read from the database at scrape
time, so every replica reports the same values for those: use max(), not sum(), across replicas.

No dependency on prometheus_client: the gateway only needs counters and fixed-bucket histograms."""
import hmac
import threading
import time
from typing import Dict, Iterable, List, Tuple

import anyio
from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, Response

router = APIRouter(tags=["health"])

LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0)
Labels = Tuple[Tuple[str, str], ...]

HELP = {
    "dow_decisions_total": ("counter", "Firewall decisions on /v1/chat/completions, by action and error code"),
    "dow_firewall_unavailable_total": ("counter", "Requests refused because authentication or authorization could not reach the ledger (fail closed)"),
    "dow_upstream_outcomes_total": ("counter", "Outcome of forwarded requests at the provider"),
    "dow_settlements_total": ("counter", "Reservations settled or released, by request status and usage basis"),
    "dow_settlement_failures_total": ("counter", "Settlements that failed and were left to the reconciler"),
    "dow_charged_micro_usd_total": ("counter", "Money charged to budgets by settlement, in micro-USD"),
    "dow_overage_micro_usd_total": ("counter", "Money charged above the reserved worst case, in micro-USD"),
    "dow_gateway_overhead_seconds": ("histogram", "Time from receiving a request to forwarding it (authorization)"),
    "dow_provider_latency_seconds": ("histogram", "Time from forwarding to the provider's response headers"),
    "dow_notifications_total": ("counter", "Notification delivery attempts, by outcome and event"),
    "dow_reservations_held": ("gauge", "Reservations currently held (shared state; same on every replica)"),
    "dow_reservations_held_micro_usd": ("gauge", "Money currently held by reservations, in micro-USD"),
    "dow_reservations_overdue": ("gauge", "Held reservations past their expiry, waiting for the reconciler"),
    "dow_approvals_pending": ("gauge", "Approval requests waiting for an operator"),
    "dow_audit_head_seq": ("gauge", "Sequence number of the newest audit event in the hash chain"),
    "dow_ready": ("gauge", "1 when this replica's readiness check passes, else 0"),
    "dow_reconciler_age_seconds": ("gauge", "Seconds since this replica's reconciler last completed"),
    "dow_metrics_scrape_errors_total": ("counter", "Scrapes in which the database gauges could not be read"),
}


UNLABELLED = {"dow_firewall_unavailable_total", "dow_settlement_failures_total", "dow_charged_micro_usd_total",
              "dow_overage_micro_usd_total", "dow_metrics_scrape_errors_total"}


class _Registry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.counters: Dict[Tuple[str, Labels], float] = {}
        self.hist: Dict[Tuple[str, Labels], List[float]] = {}  # bucket counts..., +Inf count, sum

    def inc(self, name: str, value: float = 1, **labels: str) -> None:
        key = (name, tuple(sorted((k, str(v)) for k, v in labels.items())))
        with self._lock:
            self.counters[key] = self.counters.get(key, 0) + value

    def observe(self, name: str, seconds: float, **labels: str) -> None:
        key = (name, tuple(sorted((k, str(v)) for k, v in labels.items())))
        with self._lock:
            h = self.hist.setdefault(key, [0.0] * (len(LATENCY_BUCKETS) + 2))
            for i, b in enumerate(LATENCY_BUCKETS):
                if seconds <= b:
                    h[i] += 1
            h[len(LATENCY_BUCKETS)] += 1
            h[-1] += seconds

    def snapshot(self):
        with self._lock:
            return dict(self.counters), {k: list(v) for k, v in self.hist.items()}

    def reset(self) -> None:
        with self._lock:
            self.counters.clear()
            self.hist.clear()


REGISTRY = _Registry()
inc = REGISTRY.inc
observe = REGISTRY.observe


def _esc(v: str) -> str:
    return v.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _fmt_labels(labels: Iterable[Tuple[str, str]]) -> str:
    labels = list(labels)
    return "{" + ",".join(f'{k}="{_esc(v)}"' for k, v in labels) + "}" if labels else ""


def _num(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else repr(float(v))


def _db_gauges() -> Dict[str, float]:
    from datetime import datetime, timezone
    from sqlalchemy import func, select
    from app.gateway import db
    with db.get_engine().connect() as conn:
        held = conn.execute(select(func.count(), func.coalesce(func.sum(db.reservations.c.amount_micros), 0))
                            .where(db.reservations.c.status == "held")).one()
        overdue = conn.execute(select(func.count()).where(db.reservations.c.status == "held",
                                                          db.reservations.c.expires_at < datetime.now(timezone.utc))
                               ).scalar()
        pending = conn.execute(select(func.count()).where(db.approvals.c.status == "pending")).scalar()
        head = conn.execute(select(db.audit_head.c.seq).where(db.audit_head.c.id == 1)).scalar()
    return {"dow_reservations_held": held[0], "dow_reservations_held_micro_usd": held[1],
            "dow_reservations_overdue": overdue, "dow_approvals_pending": pending,
            "dow_audit_head_seq": head or 0}


def render() -> str:
    from app.gateway.health import STATE, check_ready
    gauges: Dict[str, float] = {}
    try:
        gauges.update(_db_gauges())
    except Exception:  # noqa: BLE001  the scrape still answers; the error counter and dow_ready show the outage
        inc("dow_metrics_scrape_errors_total")
    try:
        gauges["dow_ready"] = 1 if check_ready()["ok"] else 0
    except Exception:  # noqa: BLE001
        gauges["dow_ready"] = 0
    last = STATE.get("reconciler_last_ok")
    if last is not None:
        gauges["dow_reconciler_age_seconds"] = round(time.time() - last, 3)

    counters, hists = REGISTRY.snapshot()
    out: List[str] = []
    for name, (kind, text) in HELP.items():
        out += [f"# HELP {name} {text}", f"# TYPE {name} {kind}"]
        if kind == "gauge":
            if name in gauges:
                out.append(f"{name} {_num(gauges[name])}")
        elif kind == "counter":
            series = sorted((lbl, v) for (n, lbl), v in counters.items() if n == name)
            if not series and name in UNLABELLED:
                series = [((), 0)]  # an unlabelled counter is exported from the start, so rate() and alerts work
            for lbl, v in series:
                out.append(f"{name}{_fmt_labels(lbl)} {_num(v)}")
        else:
            for (n, lbl), h in sorted(hists.items()):
                if n != name:
                    continue
                for i, b in enumerate(LATENCY_BUCKETS):
                    out.append(f"{name}_bucket{_fmt_labels(list(lbl) + [('le', repr(b))])} {_num(h[i])}")
                out.append(f"{name}_bucket{_fmt_labels(list(lbl) + [('le', '+Inf')])} {_num(h[len(LATENCY_BUCKETS)])}")
                out.append(f"{name}_sum{_fmt_labels(lbl)} {repr(round(h[-1], 6))}")
                out.append(f"{name}_count{_fmt_labels(lbl)} {_num(h[len(LATENCY_BUCKETS)])}")
    return "\n".join(out) + "\n"


@router.get("/metrics", include_in_schema=False)
async def metrics(request: Request):
    from app.gateway.config import _secret
    token = _secret("DOW_METRICS_TOKEN")
    if not token:
        return Response(status_code=404)
    given = request.headers.get("authorization", "")
    if not hmac.compare_digest(given.encode("utf-8"), f"Bearer {token}".encode("utf-8")):
        return Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
    body = await anyio.to_thread.run_sync(render)
    return PlainTextResponse(body, media_type="text/plain; version=0.0.4; charset=utf-8",
                             headers={"Cache-Control": "no-store"})
