"""Read-only admin endpoints for the AgentVault console (frontend), added after the Phase 0 audit
(docs/frontend-backend-mapping.md, gaps G1 to G5).

  G1  GET  /admin/projects/{project_id}/keys          a project's API keys (never the hash or the key itself)
  G2  GET  /admin/spend                               request volume, decisions and money per time bucket
  G4  GET  /admin/audit                               the whole audit log (admin), with filters and paging
  G5  POST /admin/projects/{project_id}/twin/preview  the Digital Twin's plans for a task, storing nothing

G3 (filters and incremental polling on GET /admin/monitor) and the filters on the per-project audit route live in
admin.py next to the routes they extend; the query helpers they use are here.

Nothing here writes to the database, reserves money or changes a policy. Every figure is computed from the
request log (dow_requests) or the audit log, the same rows the evidence package exports."""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Literal, Optional

import anyio
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import and_, or_, select

from app.gateway import metering
from app.gateway.admin import require_role
from app.gateway.db import api_keys, audit_events, projects, requests
from app.gateway.ledger import Ledger, ledger
from app.gateway.operators import Actor

router = APIRouter(prefix="/admin", tags=["gateway-admin"])

# The graduated-intervention ladder, mildest first (firewall.py). A request's ladder stage is derived from the
# fields the firewall stores: decision (ALLOW | HOLD | BLOCK) and the actions of its structured reasons.
LADDER = ("ALLOW", "WARN", "THROTTLE", "CLAMP", "DOWNGRADE", "HOLD", "BLOCK")
_ALLOWED_STAGES = ("DOWNGRADE", "CLAMP", "WARN")  # most severe first
MAX_BUCKETS = 2000
MAX_SPEND_ROWS = 1_000_000


def _utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def enforcement_action(decision: Optional[str], reasons: Any) -> str:
    """The ladder stage of one logged request, from its stored decision and reasons."""
    actions = {r.get("action") for r in (reasons or []) if isinstance(r, dict)}
    if decision == "HOLD":
        return "HOLD"
    if decision == "BLOCK":
        return "THROTTLE" if "THROTTLE" in actions else "BLOCK"
    for stage in _ALLOWED_STAGES:
        if stage in actions:
            return stage
    return "ALLOW"


# ------------------------------------------------------------------ G1: API keys
def key_view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": row["id"], "project_id": row["project_id"], "name": row["name"], "key_prefix": row["key_prefix"],
            "created_at": row["created_at"], "last_used_at": row["last_used_at"], "revoked_at": row["revoked_at"],
            "status": "revoked" if row["revoked_at"] is not None else "active"}


@router.get("/projects/{project_id}/keys")
async def list_keys(project_id: str, who: Actor = Depends(require_role("viewer"))):
    """The project's API keys, newest first. The plaintext key is shown only once, at creation; its hash is never
    returned. last_used_at is written at most once a minute."""
    def _do():
        if not ledger.get_project(project_id):
            return None
        q = (select(api_keys.c.id, api_keys.c.project_id, api_keys.c.name, api_keys.c.key_prefix,
                    api_keys.c.created_at, api_keys.c.last_used_at, api_keys.c.revoked_at)
             .where(api_keys.c.project_id == project_id).order_by(api_keys.c.created_at.desc()))
        with ledger.engine.connect() as conn:
            return [key_view(dict(r)) for r in conn.execute(q).mappings().all()]
    out = await anyio.to_thread.run_sync(_do)
    if out is None:
        raise HTTPException(404, "Project not found")
    return {"keys": out}


# ------------------------------------------------------------------ G2: spend and volume over time
def _bucket_start(t: datetime, bucket: str) -> datetime:
    if bucket == "minute":
        return t.replace(second=0, microsecond=0)
    if bucket == "hour":
        return t.replace(minute=0, second=0, microsecond=0)
    return t.replace(hour=0, minute=0, second=0, microsecond=0)


_STEP = {"minute": timedelta(minutes=1), "hour": timedelta(hours=1), "day": timedelta(days=1)}


def _empty_bucket(t: datetime) -> Dict[str, Any]:
    return {"t": t, "requests": 0, "forwarded": 0, "in_flight": 0, "errors": 0,
            "actions": {a: 0 for a in LADDER}, "reserved_micros": 0, "settled_micros": 0}


def spend_series(project_ids: Optional[List[str]], since: datetime, until: datetime, bucket: str,
                 agent_id: Optional[str] = None, provider_mode: Optional[str] = None) -> Dict[str, Any]:
    """Buckets of the request log by created_at (UTC). reserved = what the firewall reserved for requests it let
    through; settled = what the ledger charged (provider usage, an estimate, or the full reservation when the
    outcome is unknown, see usage_source). In-flight requests count in reserved but not yet in settled."""
    start = _bucket_start(since, bucket)
    buckets: Dict[datetime, Dict[str, Any]] = {}
    t = start
    while t < until:
        buckets[t] = _empty_bucket(t)
        t += _STEP[bucket]
    agents, models = set(), set()
    usage_sources: Dict[str, int] = {}
    conds = [requests.c.created_at >= since, requests.c.created_at < until]
    if project_ids is not None:
        conds.append(requests.c.project_id.in_(project_ids))
    if agent_id:
        conds.append(requests.c.agent_id == agent_id)
    q = select(requests.c.created_at, requests.c.decision, requests.c.reasons, requests.c.status,
               requests.c.reserved_micros, requests.c.actual_micros, requests.c.agent_id, requests.c.model,
               requests.c.usage_source, requests.c.upstream_status).where(and_(*conds))
    if provider_mode:
        q = q.where(requests.c.project_id.in_(select(projects.c.id).where(projects.c.provider_mode == provider_mode)))
    rows = 0
    with ledger.engine.connect() as conn:
        for r in conn.execute(q.limit(MAX_SPEND_ROWS + 1)).mappings():
            rows += 1
            if rows > MAX_SPEND_ROWS:
                raise ValueError(f"More than {MAX_SPEND_ROWS} requests in the range; narrow it")
            b = buckets.get(_bucket_start(_utc(r["created_at"]), bucket))
            if b is None:
                continue
            b["requests"] += 1
            b["actions"][enforcement_action(r["decision"], r["reasons"])] += 1
            if r["decision"] == "ALLOW":
                b["forwarded"] += 1
                b["reserved_micros"] += r["reserved_micros"] or 0
            if r["status"] == "in_flight":
                b["in_flight"] += 1
            elif r["actual_micros"] is not None:
                b["settled_micros"] += r["actual_micros"]
            if r["upstream_status"] is not None and r["upstream_status"] >= 400:
                b["errors"] += 1
            if r["agent_id"]:
                agents.add(r["agent_id"])
            if r["model"]:
                models.add(r["model"])
            if r["usage_source"]:
                usage_sources[r["usage_source"]] = usage_sources.get(r["usage_source"], 0) + 1
    series = []
    totals = _empty_bucket(start)
    for b in buckets.values():
        for k in ("requests", "forwarded", "in_flight", "errors", "reserved_micros", "settled_micros"):
            totals[k] += b[k]
        for a in LADDER:
            totals["actions"][a] += b["actions"][a]
        series.append(_usd_bucket(b))
    total_view = _usd_bucket(totals)
    total_view.pop("t")
    total_view.update({"active_agents": len(agents), "models": sorted(models), "usage_sources": usage_sources})
    return {"since": since, "until": until, "bucket": bucket, "series": series, "totals": total_view}


def _usd_bucket(b: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in b.items() if not k.endswith("_micros")}
    out["actions"] = dict(b["actions"])
    out["reserved_usd"] = metering.usd(b["reserved_micros"])
    out["settled_usd"] = metering.usd(b["settled_micros"])
    out["reserved_micros"], out["settled_micros"] = b["reserved_micros"], b["settled_micros"]
    return out


@router.get("/spend")
async def spend(since: Optional[datetime] = None, until: Optional[datetime] = None,
                bucket: Literal["minute", "hour", "day"] = "hour", project_id: Optional[str] = None,
                agent_id: Optional[str] = None, provider_mode: Optional[Literal["provider", "mock"]] = None,
                who: Actor = Depends(require_role("viewer"))):
    """Request volume, ladder actions and money (reserved, settled) per time bucket, from the request log.
    Defaults: the last 24 hours in hourly buckets. A project-scoped operator sees only its projects.
    provider_mode=provider leaves out mock-mode projects (Security Lab and test projects)."""
    now = datetime.now(timezone.utc)
    until = _utc(until) or now
    since = _utc(since) or (until - timedelta(hours=24))
    if since >= until:
        raise HTTPException(400, "since must be before until")
    if (until - since) / _STEP[bucket] > MAX_BUCKETS:
        raise HTTPException(400, f"At most {MAX_BUCKETS} buckets: use a larger bucket or a shorter range")
    if project_id is not None:
        if not who.sees(project_id):
            raise HTTPException(404, "Not found")
        scope: Optional[List[str]] = [project_id]
    else:
        scope = None if who.project_ids is None else list(who.project_ids)
    try:
        return await anyio.to_thread.run_sync(lambda: spend_series(scope, since, until, bucket, agent_id, provider_mode))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


# ------------------------------------------------------------------ G3: request-log query used by /admin/monitor
def monitor_query(project_id: Optional[str] = None, since: Optional[datetime] = None,
                  before: Optional[datetime] = None, agent_id: Optional[str] = None, run_id: Optional[str] = None,
                  model: Optional[str] = None, decision: Optional[str] = None, status: Optional[str] = None,
                  limit: int = 50):
    """since: requests created OR completed after this instant (so a poll also picks up settlements of requests it
    saw in flight). before: requests created strictly before it (paging back in time)."""
    q = select(requests)
    if project_id:
        q = q.where(requests.c.project_id == project_id)
    if since is not None:
        q = q.where(or_(requests.c.created_at > since, requests.c.completed_at > since))
    if before is not None:
        q = q.where(requests.c.created_at < before)
    if agent_id:
        q = q.where(requests.c.agent_id == agent_id)
    if run_id:
        q = q.where(requests.c.run_id == run_id)
    if model:
        q = q.where(or_(requests.c.model == model, requests.c.requested_model == model))
    if decision:
        q = q.where(requests.c.decision == decision)
    if status:
        q = q.where(requests.c.status == status)
    return q.order_by(requests.c.created_at.desc()).limit(limit)


# ------------------------------------------------------------------ G4: audit log with filters
def audit_query(project_id: Optional[str] = None, no_project: bool = False, action: Optional[str] = None,
                actor: Optional[str] = None, since: Optional[datetime] = None, until: Optional[datetime] = None,
                before_seq: Optional[int] = None, limit: int = 100) -> List[Dict[str, Any]]:
    """Newest first (by chain sequence). action ending in '.' is a prefix match (e.g. 'budget.')."""
    q = select(audit_events)
    if project_id:
        q = q.where(audit_events.c.project_id == project_id)
    elif no_project:
        q = q.where(audit_events.c.project_id.is_(None))
    if action:
        q = q.where(audit_events.c.action.startswith(action) if action.endswith(".")
                    else audit_events.c.action == action)
    if actor:
        q = q.where(audit_events.c.actor == actor)
    if since is not None:
        q = q.where(audit_events.c.created_at >= since)
    if until is not None:
        q = q.where(audit_events.c.created_at < until)
    if before_seq is not None:
        q = q.where(audit_events.c.seq < before_seq)
    with ledger.engine.connect() as conn:
        rows = conn.execute(q.order_by(audit_events.c.seq.desc(), audit_events.c.created_at.desc())
                            .limit(limit)).mappings().all()
    return [dict(r) for r in rows]


@router.get("/audit")
async def audit_all(project_id: Optional[str] = None, no_project: bool = False, action: Optional[str] = None,
                    actor: Optional[str] = None, since: Optional[datetime] = None, until: Optional[datetime] = None,
                    before_seq: Optional[int] = None, limit: int = 100, who: Actor = Depends(require_role("admin"))):
    """The audit log across projects, including events with no project (logins, operator and channel changes,
    reconciler runs, retention). Admin only. Page back with before_seq = the last event's seq."""
    rows = await anyio.to_thread.run_sync(lambda: audit_query(
        project_id, no_project, action, actor, _utc(since), _utc(until), before_seq, max(1, min(limit, 1000))))
    return {"events": rows, "next_before_seq": rows[-1]["seq"] if len(rows) >= max(1, min(limit, 1000)) else None}


# ------------------------------------------------------------------ G5: Digital Twin preview
class TaskIn(BaseModel):
    description: str = Field(min_length=1, max_length=20000)
    context_length: Optional[int] = Field(default=None, ge=0, le=10_000_000)
    complexity_level: Optional[Literal["simple", "medium", "complex"]] = None


class PreviewIn(BaseModel):
    task: TaskIn
    plan_name: Optional[str] = Field(default=None, max_length=100)
    margin: Optional[float] = Field(default=None, ge=1.0, le=5.0)


@router.post("/projects/{project_id}/twin/preview")
async def twin_preview(project_id: str, body: PreviewIn, who: Actor = Depends(require_role("operator"))):
    """What POST /v1/dow/runs would predict and select for this task in this project right now, without registering
    a run, creating a budget or reserving anything. The same twin, calibration and gateway policy check are used.
    All figures are SIMULATED estimates of LLM cost through the gateway (tool costs are not observed)."""
    from app.gateway import twin_link

    def _do():
        project = ledger.get_project(project_id)
        if not project:
            return None
        task = body.task.model_dump(exclude_none=True)
        margin = body.margin or twin_link.DEFAULT_MARGIN
        pred = twin_link.predict(task, body.plan_name, project)
        history = ledger.list_run_predictions(project_id)
        calibration = twin_link.calibrate(pred["plans"], history, task)
        row = next((b for b in ledger.list_budgets(project_id) if b["scope_type"] == "project"
                    and b.get("period", "total") == "total"), None)
        remaining = None if not row or row["limit_micros"] is None else Ledger.remaining(row)
        twin_link.gateway_policy_check(pred["plans"], project, remaining, margin)
        sel = twin_link.select_plan(pred)
        sel["selection"]["calibration"] = calibration
        limits = None if sel["held"] else twin_link.run_limits(sel, margin)
        return {
            "project_id": project_id, "provenance": "SIMULATED", "stored": False, "margin": margin,
            "held": sel["held"], "selected_plan": sel.get("plan_name"), "selection": sel["selection"],
            "plans": twin_link.plans_view(sel["plans"]),
            "project_remaining_usd": None if remaining is None else metering.usd(remaining),
            "enforced_run_limit_usd": None if limits is None else metering.usd(limits["limit_micros"]),
            "enforced_run_request_limit": None if limits is None else limits["request_limit"],
            "twin_policy_enforced": pred["twin_policy_enforced"], "explanation": pred.get("explanation"),
            "note": "Preview only: nothing was stored. Estimates cover LLM calls through the gateway, not tool costs. "
                    "A real run is registered by the application with POST /v1/dow/runs.",
        }
    try:
        out = await anyio.to_thread.run_sync(_do)
    except (ValueError, TypeError) as exc:
        raise HTTPException(400, str(exc))
    if out is None:
        raise HTTPException(404, "Project not found")
    return out
