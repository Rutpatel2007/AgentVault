"""Admin API for projects, keys, budgets, approvals, audit, reconciliation and operators.

Authentication (Phase 4.4): individual operators log in with POST /admin/login and send the returned
session token as a Bearer token. Roles: viewer (read), operator (+ approvals, kill switch, key revocation,
reconciler), admin (+ projects, keys, limits, policy, charge corrections, operators); see operators.py.
DOW_ADMIN_TOKEN, if set, is a shared bootstrap / break-glass admin recorded as "bootstrap-admin", never as
a person. Every change is audited with the verified identity (name, role, operator id, auth method);
refusals for insufficient role are audited as auth.denied."""
import secrets
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

import anyio
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.gateway import metering
from app.gateway.config import get_settings
from app.gateway import evidence, operators
from app.gateway.ledger import ApprovalError, Ledger, ledger
from app.gateway.operators import Actor, OperatorError

router = APIRouter(prefix="/admin", tags=["gateway-admin"])


def _bearer_token(authorization: Optional[str]) -> str:
    return (authorization or "")[7:].strip() if (authorization or "").lower().startswith("bearer ") else ""


def identify(authorization: Optional[str] = Header(default=None)) -> Actor:
    """The verified caller: an operator session (dow_op_...) or the DOW_ADMIN_TOKEN bootstrap identity.
    X-DoW-Actor is NOT trusted any more: identity comes only from authentication."""
    supplied = _bearer_token(authorization)
    if supplied.startswith(operators.TOKEN_PREFIX):
        who = operators.authenticate_session(supplied)
        if who is None:
            raise HTTPException(401, "Invalid, expired or revoked operator session")
        return who
    # Missing or wrong credentials are always 401, whether or not a bootstrap token is configured: the response
    # must not tell an unauthenticated caller how the server is configured.
    token = get_settings().admin_token
    if not supplied:
        raise HTTPException(401, "Missing credentials: log in with POST /admin/login and send the session token",
                            headers={"WWW-Authenticate": "Bearer"})
    if not token or not secrets.compare_digest(supplied, token):
        raise HTTPException(401, "Invalid credentials", headers={"WWW-Authenticate": "Bearer"})
    if not get_settings().admin_token_after_setup and operators.enabled_admin_exists():
        raise HTTPException(401, "The bootstrap admin token is disabled now that an admin operator exists; log in "
                            "with POST /admin/login (DOW_ADMIN_TOKEN_AFTER_SETUP=1 keeps it as break-glass)",
                            headers={"WWW-Authenticate": "Bearer"})
    return operators.bootstrap_actor()


async def _deny(who: Actor, action: str, target: Optional[str] = None):
    await anyio.to_thread.run_sync(lambda: ledger.audit(None, who, "auth.denied", target,
                                                        {"attempted": action, "role": who.role}))
    raise HTTPException(403, f"Role '{who.role}' may not {action}")


# Path parameters that name an object owned by one project, and the table that says which.
_OWNED_BY = {"key_id": "api_keys", "approval_id": "approvals", "request_id": "requests"}
# Routes a project-scoped operator may call without a project in the path; each filters its own results.
_SCOPED_LISTS = {("GET", "/admin/projects"), ("GET", "/admin/spend")}


def _owning_project(request: Request) -> Optional[str]:
    params = request.path_params
    if params.get("project_id"):
        return params["project_id"]
    for name, table in _OWNED_BY.items():
        if params.get(name):
            from sqlalchemy import select
            from app.gateway import db as gwdb
            t = getattr(gwdb, table)
            with ledger.engine.connect() as conn:
                row = conn.execute(select(t.c.project_id).where(t.c.id == params[name])).first()
            return row[0] if row else None
    return None


def require_role(role: str):
    async def dep(request: Request, who: Actor = Depends(identify)) -> Actor:
        if not who.can(role):
            await _deny(who, f"{request.method} {request.url.path}", None)
        if who.project_ids is not None:
            # A project-scoped operator acts only inside its projects; anything spanning projects is refused.
            route = getattr(request.scope.get("route"), "path", request.url.path)
            if (request.method, route) not in _SCOPED_LISTS:
                pid = await anyio.to_thread.run_sync(_owning_project, request)
                if not who.sees(pid):
                    await anyio.to_thread.run_sync(lambda: ledger.audit(
                        None, who, "auth.denied", pid, {"attempted": f"{request.method} {request.url.path}",
                                                         "reason": "outside_project_scope"}))
                    # 404, not 403: a scoped operator does not learn which other projects or objects exist
                    raise HTTPException(404, "Not found")
        return who
    return dep


class PolicyFields(BaseModel):
    require_run_id: Optional[bool] = None
    key_daily_new_scopes: Optional[int] = Field(default=None, ge=0)
    key_requests_per_minute: Optional[int] = Field(default=None, gt=0)
    approval_max_extension_usd: Optional[float] = Field(default=None, ge=0)
    approval_ttl_s: Optional[int] = Field(default=None, gt=0)
    warn_at_pct: Optional[int] = Field(default=None, ge=1, le=100)
    downgrade_models: Optional[dict] = None
    reasoning_effort: Optional[Literal["none", "minimal", "low", "medium", "high"]] = None
    reasoning_reserve_tokens: Optional[int] = Field(default=None, ge=0)
    run_child_limit: Optional[int] = Field(default=None, ge=0)
    twin_policy: Optional[dict] = None  # Digital Twin policy (max_cost, max_steps, ..., min_quality, max_risk)


def _policy_values(fields: dict) -> dict:
    if "approval_max_extension_usd" in fields:
        fields["approval_max_extension_micros"] = metering.micros(fields.pop("approval_max_extension_usd"))
    return fields


class ProjectIn(PolicyFields):
    name: str = Field(min_length=1, max_length=200)
    # "mock": requests go to the built-in mock provider (free, MOCK_PROVIDER evidence). Fixed at creation.
    provider_mode: Literal["provider", "mock"] = "provider"
    budget_usd: Optional[float] = Field(default=None, ge=0)
    allowed_models: Optional[List[str]] = None
    default_max_output_tokens: int = Field(default=1024, gt=0)
    max_output_tokens: int = Field(default=4096, gt=0)
    allow_clamp: bool = True
    min_output_tokens: int = Field(default=64, gt=0)
    agent_budget_usd: Optional[float] = Field(default=None, ge=0)
    run_budget_usd: Optional[float] = Field(default=None, ge=0)
    run_request_limit: Optional[int] = Field(default=None, gt=0)
    daily_budget_usd: Optional[float] = Field(default=None, ge=0)
    monthly_budget_usd: Optional[float] = Field(default=None, ge=0)
    key_daily_budget_usd: Optional[float] = Field(default=None, ge=0)


class ProjectPatch(PolicyFields):
    status: Optional[Literal["active", "suspended"]] = None
    allowed_models: Optional[List[str]] = None
    default_max_output_tokens: Optional[int] = Field(default=None, gt=0)
    max_output_tokens: Optional[int] = Field(default=None, gt=0)
    allow_clamp: Optional[bool] = None
    min_output_tokens: Optional[int] = Field(default=None, gt=0)
    agent_budget_usd: Optional[float] = Field(default=None, ge=0)
    run_budget_usd: Optional[float] = Field(default=None, ge=0)
    run_request_limit: Optional[int] = Field(default=None, gt=0)
    key_daily_budget_usd: Optional[float] = Field(default=None, ge=0)


class KeyIn(BaseModel):
    name: str = ""


class BudgetIn(BaseModel):
    scope_type: Literal["project", "key", "agent", "run"]
    scope_key: str = ""  # key: the API key id (key_...), agent: agent name, run: run id
    period: Literal["total", "day", "month", "minute"] = "total"
    limit_usd: Optional[float] = Field(default=None, ge=0)
    clear_limit: bool = False
    request_limit: Optional[int] = Field(default=None, gt=0)
    child_limit: Optional[int] = Field(default=None, ge=0)  # key day rows: new run/agent scopes per day
    status: Optional[Literal["active", "killed"]] = None


class DecisionIn(BaseModel):
    amount_usd: Optional[float] = Field(default=None, gt=0)  # default: the suggested amount
    ttl_s: Optional[int] = Field(default=None, gt=0)  # capped to the budget window's end
    note: Optional[str] = Field(default=None, max_length=2000)


def budget_view(b: dict) -> dict:
    return {
        "id": b["id"], "scope_type": b["scope_type"], "scope_key": b["scope_key"], "parent_key": b["parent_key"],
        "period": b.get("period", "total"), "window_start": b.get("window_start"),
        "limit_usd": None if b["limit_micros"] is None else metering.usd(b["limit_micros"]),
        "spent_usd": metering.usd(b["spent_micros"]), "reserved_usd": metering.usd(b["reserved_micros"]),
        "remaining_usd": None if b["limit_micros"] is None else metering.usd(Ledger.remaining(b)),
        "request_limit": b["request_limit"], "request_count": b["request_count"], "status": b["status"],
        "child_count": b.get("child_count"), "child_limit": b.get("child_limit"),
        "extension_usd": metering.usd(Ledger.active_extension(b)) or None,
        "extension_expires_at": b.get("extension_expires_at") if Ledger.active_extension(b) else None,
        "extension_approval_id": b.get("extension_approval_id") if Ledger.active_extension(b) else None,
    }


def approval_view(a: dict) -> dict:
    out = {k: v for k, v in a.items() if not k.endswith("_micros") and k != "dedupe_key"}
    for k in ("spent", "limit", "suggested", "granted"):
        v = a.get(f"{k}_micros")
        out[f"{k}_usd"] = None if v is None else metering.usd(v)
    return out


def project_view(p: dict) -> dict:
    out = {k: v for k, v in p.items() if not k.endswith("_micros")}
    out["agent_budget_usd"] = None if p["agent_budget_micros"] is None else metering.usd(p["agent_budget_micros"])
    out["run_budget_usd"] = None if p["run_budget_micros"] is None else metering.usd(p["run_budget_micros"])
    out["key_daily_budget_usd"] = (None if p.get("key_daily_budget_micros") is None
                                   else metering.usd(p["key_daily_budget_micros"]))
    out["approval_max_extension_usd"] = (None if p.get("approval_max_extension_micros") is None
                                         else metering.usd(p["approval_max_extension_micros"]))
    return out


def request_view(r: dict) -> dict:
    out = {k: v for k, v in r.items() if not k.endswith("_micros")}
    out["reserved_usd"] = metering.usd(r["reserved_micros"])
    out["actual_usd"] = None if r["actual_micros"] is None else metering.usd(r["actual_micros"])
    return out


@router.post("/projects")
async def create_project(body: ProjectIn, request: Request, who: Actor = Depends(require_role("admin"))):
    actor = who
    policy = _policy_values(body.model_dump(include=set(PolicyFields.model_fields), exclude_none=True))

    def _do():
        p = ledger.create_project(
            body.name, budget_micros=metering.micros(body.budget_usd), allowed_models=body.allowed_models,
            default_max_output_tokens=body.default_max_output_tokens, max_output_tokens=body.max_output_tokens,
            allow_clamp=body.allow_clamp, min_output_tokens=body.min_output_tokens,
            agent_budget_micros=metering.micros(body.agent_budget_usd),
            run_budget_micros=metering.micros(body.run_budget_usd), run_request_limit=body.run_request_limit,
            daily_budget_micros=metering.micros(body.daily_budget_usd),
            monthly_budget_micros=metering.micros(body.monthly_budget_usd),
            key_daily_budget_micros=metering.micros(body.key_daily_budget_usd), provider_mode=body.provider_mode,
            **policy,
        )
        ledger.audit(p["id"], actor, "project.created", p["id"], {"name": body.name, "provider_mode": body.provider_mode})
        return project_view(p)
    try:
        return await anyio.to_thread.run_sync(_do)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.patch("/projects/{project_id}")
async def patch_project(project_id: str, body: ProjectPatch, request: Request, who: Actor = Depends(require_role("admin"))):
    fields = _policy_values(body.model_dump(exclude_unset=True))
    for usd_key in ("agent_budget_usd", "run_budget_usd", "key_daily_budget_usd"):
        if usd_key in fields:
            fields[usd_key.replace("_usd", "_micros")] = metering.micros(fields.pop(usd_key))
    try:
        p = await anyio.to_thread.run_sync(lambda: ledger.update_project(project_id, **fields))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if not p:
        raise HTTPException(404, "Project not found")
    await anyio.to_thread.run_sync(lambda: ledger.audit(project_id, who, "project.updated", project_id,
                                                        {"fields": _jsonable(fields)}))
    return project_view(p)


def _jsonable(d: dict) -> dict:
    return {k: (v if isinstance(v, (str, int, float, bool, list, dict)) or v is None else str(v)) for k, v in d.items()}


@router.post("/projects/{project_id}/keys")
async def create_key(project_id: str, body: KeyIn, request: Request, who: Actor = Depends(require_role("admin"))):
    if not await anyio.to_thread.run_sync(ledger.get_project, project_id):
        raise HTTPException(404, "Project not found")
    row, plaintext = await anyio.to_thread.run_sync(ledger.create_api_key, project_id, body.name)
    await anyio.to_thread.run_sync(lambda: ledger.audit(project_id, who, "key.created", row["id"],
                                                        {"name": body.name, "prefix": row["key_prefix"]}))
    return {**row, "api_key": plaintext, "note": "Store this key now. It is not shown again."}


@router.delete("/keys/{key_id}")
async def revoke_key(key_id: str, request: Request, who: Actor = Depends(require_role("operator"))):
    if not await anyio.to_thread.run_sync(ledger.revoke_api_key, key_id):
        raise HTTPException(404, "Key not found or already revoked")
    await anyio.to_thread.run_sync(lambda: ledger.audit(ledger.key_project(key_id), who, "key.revoked", key_id))
    return {"revoked": key_id}


@router.put("/projects/{project_id}/budgets")
async def set_budget(project_id: str, body: BudgetIn, request: Request, who: Actor = Depends(require_role("operator"))):
    fields: Dict[str, Any] = {}
    if body.clear_limit:
        fields["limit_micros"] = None
    elif body.limit_usd is not None:
        fields["limit_micros"] = metering.micros(body.limit_usd)
    if body.request_limit is not None:
        fields["request_limit"] = body.request_limit
    if body.child_limit is not None:
        fields["child_limit"] = body.child_limit
    if body.status is not None:
        fields["status"] = body.status
    if set(fields) - {"status"} and not who.can("admin"):
        await _deny(who, "budget.update", project_id)
    if body.scope_type == "run":
        existing = await anyio.to_thread.run_sync(ledger.run_row, project_id, body.scope_key)
        if existing and existing["status"] == "held":
            # A held run (no admissible Digital Twin plan) is released only through the audited resolve
            # workflow, never by editing its budget row.
            raise HTTPException(409, "Run is held for lack of an admissible plan; use "
                                     f"POST /admin/projects/{project_id}/runs/{body.scope_key}/resolve")
    b = await anyio.to_thread.run_sync(lambda: ledger.set_budget(project_id, body.scope_type, body.scope_key, body.period, **fields))
    if not b:
        raise HTTPException(404, "Project not found")
    action = "budget.killed" if body.status == "killed" else ("budget.reactivated" if body.status == "active" else "budget.updated")
    await anyio.to_thread.run_sync(lambda: ledger.audit(project_id, who, action, b["id"], {
        "scope": f"{body.scope_type}:{body.scope_key}", "period": body.period, "fields": _jsonable(fields)}))
    return budget_view(b)


@router.get("/projects/{project_id}/usage")
async def project_usage(project_id: str, limit: int = 50, run_id: Optional[str] = None, who: Actor = Depends(require_role("viewer"))):
    def _do():
        p = ledger.get_project(project_id)
        if not p:
            return None
        return {
            "project": project_view(p),
            "budgets": [budget_view(b) for b in ledger.list_budgets(project_id)],
            "requests": [request_view(r) for r in ledger.list_requests(project_id, limit=min(limit, 500), run_id=run_id)],
        }
    out = await anyio.to_thread.run_sync(_do)
    if out is None:
        raise HTTPException(404, "Project not found")
    return out


@router.get("/projects/{project_id}/approvals")
async def list_approvals(project_id: str, status: Optional[str] = None, limit: int = 100, who: Actor = Depends(require_role("viewer"))):
    rows = await anyio.to_thread.run_sync(lambda: ledger.list_approvals(project_id, status, min(limit, 500)))
    return {"approvals": [approval_view(a) for a in rows]}


async def _decide(approval_id: str, body: DecisionIn, who: Actor, approve: bool):
    try:
        a = await anyio.to_thread.run_sync(lambda: ledger.decide_approval(
            approval_id, who, approve, metering.micros(body.amount_usd), body.ttl_s, body.note))
    except ApprovalError as exc:
        status = {"not_found": 404, "not_pending": 409, "expired": 409, "above_hard_max": 400,
                  "invalid_amount": 400, "approvals_disabled": 400, "actor_required": 400}.get(exc.code, 400)
        raise HTTPException(status, {"code": exc.code, "message": str(exc)})
    return {**approval_view(a), "decided_by_role": who.role, "decided_by_auth": who.method}


@router.post("/approvals/{approval_id}/approve")
async def approve(approval_id: str, request: Request, body: Optional[DecisionIn] = None, who: Actor = Depends(require_role("operator"))):
    return await _decide(approval_id, body or DecisionIn(), who, True)


@router.post("/approvals/{approval_id}/reject")
async def reject(approval_id: str, request: Request, body: Optional[DecisionIn] = None, who: Actor = Depends(require_role("operator"))):
    return await _decide(approval_id, body or DecisionIn(), who, False)


@router.get("/projects/{project_id}/audit")
async def audit_log(project_id: str, limit: int = 100, action: Optional[str] = None, actor: Optional[str] = None,
                    since: Optional[datetime] = None, until: Optional[datetime] = None,
                    before_seq: Optional[int] = None, who: Actor = Depends(require_role("viewer"))):
    """The project's audit events, newest first. action ending in '.' matches a prefix ('budget.'); page back
    with before_seq = the last event's seq."""
    from app.gateway.console_api import _utc, audit_query
    n = max(1, min(limit, 1000))
    rows = await anyio.to_thread.run_sync(lambda: audit_query(
        project_id, False, action, actor, _utc(since), _utc(until), before_seq, n))
    return {"events": rows, "next_before_seq": rows[-1]["seq"] if len(rows) >= n else None}


@router.get("/audit/verify")
async def audit_verify(who: Actor = Depends(require_role("admin"))):
    """Re-computes the audit log's hash chain. ok=false names the first event that was changed or removed."""
    return await anyio.to_thread.run_sync(ledger.verify_audit_chain)


@router.get("/projects/{project_id}/reconciliation")
async def reconciliation(project_id: str, who: Actor = Depends(require_role("viewer"))):
    if not await anyio.to_thread.run_sync(ledger.get_project, project_id):
        raise HTTPException(404, "Project not found")
    r = await anyio.to_thread.run_sync(ledger.reconciliation_report, project_id)
    for k in [k for k in r if k.endswith("_micros")]:
        r[k.replace("_micros", "_usd")] = metering.usd(r[k])
    return r


@router.get("/projects/{project_id}/prediction-accuracy")
async def prediction_accuracy(project_id: str, who: Actor = Depends(require_role("viewer"))):
    from app.gateway import twin_link
    rows = await anyio.to_thread.run_sync(ledger.list_run_predictions, project_id)
    report = twin_link.accuracy(rows)
    report["runs"] = [{"run_id": r["run_id"], "plan": r["plan_name"], "status": r["status"],
                       "predicted_usd": metering.usd(r["predicted_micros"]),
                       "actual_usd": None if r["actual_micros"] is None else metering.usd(r["actual_micros"]),
                       "enforced": r["enforced"]} for r in rows[:200]]
    return report


class ResolveRunIn(BaseModel):
    decision: Literal["approve_plan", "reject"]
    plan_name: Optional[str] = Field(default=None, max_length=100)
    note: Optional[str] = Field(default=None, max_length=2000)


@router.post("/projects/{project_id}/runs/{run_id:path}/resolve")
async def resolve_held_run(project_id: str, run_id: str, body: ResolveRunIn,
                           who: Actor = Depends(require_role("operator"))):
    """Resolves a run the Digital Twin held (no admissible plan). approve_plan: the named plan must pass the
    gateway's hard checks NOW (priced, allowed model, its enforced budget fits the project's remaining money); an
    operator may accept a plan the twin's soft policy rejected (quality, risk, steps), and that override is
    audited. Its upper bound x margin becomes the run's budget. reject: the run's budget is killed."""
    from app.gateway import twin_link

    def _do():
        pred = ledger.get_run_prediction(project_id, run_id)
        project = ledger.get_project(project_id)
        if not pred or not project:
            raise ApprovalError("not_found", "No registered run with this id")
        plan = limits = None
        if body.decision == "approve_plan":
            plans = [dict(p) for p in (pred["plans"] or [])]
            plan = next((p for p in plans if p["plan_name"].lower() == (body.plan_name or "").lower()), None)
            if plan is None:
                raise ApprovalError("plan_required", "plan_name must name one of the run's stored plans: "
                                    + ", ".join(p["plan_name"] for p in plans))
            row = next((b for b in ledger.list_budgets(project_id) if b["scope_type"] == "project"
                        and b.get("period", "total") == "total"), None)
            remaining = None if not row or row["limit_micros"] is None else Ledger.remaining(row)
            margin = pred.get("margin") or twin_link.DEFAULT_MARGIN
            twin_link.gateway_policy_check([plan], project, remaining, margin)
            if not plan["gateway_policy"]["fits"]:
                raise ApprovalError("plan_violates_gateway_policy", "; ".join(plan["gateway_policy"]["problems"]))
            limits = twin_link.run_limits({"upper_micros": plan["upper_micros"],
                                           "expected_llm_calls": plan["assumptions"]["llm_calls"],
                                           "expected_retries": plan["assumptions"]["retries"]}, margin)
        note = body.note
        if plan is not None and not plan["twin_policy"]["admissible"]:
            note = ((note + " | ") if note else "") + "operator override of twin policy: " + \
                "; ".join(plan["twin_policy"]["rejections"])
        return ledger.resolve_held_run(project_id, run_id, who, body.decision == "approve_plan", plan, limits, note)
    try:
        row = await anyio.to_thread.run_sync(_do)
    except ApprovalError as exc:
        status = {"not_found": 404, "not_held": 409, "actor_required": 400}.get(exc.code, 400)
        raise HTTPException(status, {"code": exc.code, "message": str(exc)})
    from app.gateway.router import _run_view
    return _run_view(row)


@router.get("/projects/{project_id}/held-runs")
async def held_runs(project_id: str, who: Actor = Depends(require_role("viewer"))):
    """Runs waiting for an operator because no Digital Twin plan was admissible."""
    from app.gateway import twin_link
    rows = await anyio.to_thread.run_sync(ledger.list_run_predictions, project_id)
    return [{"run_id": r["run_id"], "status": r["status"], "created_at": r["created_at"], "task": r["task"],
             "selection": r["selection"], "plans": twin_link.plans_view(r["plans"])}
            for r in rows if r["status"] == "held"]


@router.get("/projects/{project_id}/twin/{run_id:path}")
async def twin_comparison(project_id: str, run_id: str, who: Actor = Depends(require_role("viewer"))):
    """Digital Twin live comparison for one registered run: the plans stored before execution, what the run
    has done so far (request log), and after completion the prediction error against the ledger."""
    from app.gateway import twin_link
    out = await anyio.to_thread.run_sync(twin_link.run_comparison, ledger, project_id, run_id)
    if out is None:
        raise HTTPException(404, "No registered (twin-predicted) run with this id")
    return out


@router.get("/projects/{project_id}/runs/{run_id:path}")
async def run_tree(project_id: str, run_id: str, who: Actor = Depends(require_role("viewer"))):
    from app.gateway.router import tree_view
    t = await anyio.to_thread.run_sync(ledger.run_tree, project_id, run_id)
    if t is None:
        raise HTTPException(404, "Run not found")
    return tree_view(t)


@router.get("/requests/{request_id}")
async def request_detail(request_id: str, who: Actor = Depends(require_role("viewer"))):
    """One request's ledger record with its lifecycle trace, uncertainty and provider evidence."""
    req = await anyio.to_thread.run_sync(ledger.get_request, request_id)
    if not req:
        raise HTTPException(404, "Request not found")
    events = await anyio.to_thread.run_sync(ledger.list_request_events, request_id)
    key_hash = await anyio.to_thread.run_sync(ledger.key_hash_of, req.get("api_key_id"))
    ev = evidence.evidence_record(req, key_hash)
    for k in [k for k in req if k.endswith("_micros")]:
        req[k.replace("_micros", "_usd")] = None if req[k] is None else metering.usd(req[k])
    return {"request": req, "evidence": ev,
            "trace": [{"seq": e["seq"], "stage": e["stage"], "at": e["at"], "data": e["data"]} for e in events]}


@router.get("/projects/{project_id}/evidence")
async def export_evidence(project_id: str, since: Optional[datetime] = None, until: Optional[datetime] = None,
                          run_id: Optional[str] = None, who: Actor = Depends(require_role("viewer"))):
    """Evidence package (zip): requests with provenance, lifecycle traces, reservations, budgets, approvals,
    audit, Digital Twin predictions, reconciliation, and manifest.json with SHA-256 per file."""
    try:
        pkg = await anyio.to_thread.run_sync(lambda: evidence.build_package(
            project_id, since=since, until=until, run_id=run_id, exported_by=who))
    except KeyError:
        raise HTTPException(404, "Project not found")
    await anyio.to_thread.run_sync(lambda: ledger.audit(project_id, who, "evidence.exported", None, {
        "manifest_sha256": pkg["manifest_sha256"], "requests": pkg["manifest"]["counts"]["requests"],
        "filters": pkg["manifest"]["filters"]}))
    name = f"dow-evidence-{project_id}-{pkg['manifest_sha256'][:12]}.zip"
    return Response(pkg["zip"], media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{name}"', "X-DoW-Manifest-SHA256": pkg["manifest_sha256"]})


class CorrectionIn(BaseModel):
    actual_usd: Optional[float] = Field(default=None, ge=0)
    input_tokens: Optional[int] = Field(default=None, ge=0)
    output_tokens: Optional[int] = Field(default=None, ge=0)  # billable output incl. reasoning
    source: str = Field(min_length=1, max_length=200)  # e.g. "provider_billing_export:2026-11-30"
    note: Optional[str] = Field(default=None, max_length=2000)


@router.post("/requests/{request_id}/correct")
async def correct_request(request_id: str, body: CorrectionIn, request: Request, who: Actor = Depends(require_role("admin"))):
    """Late reconciliation: replace an uncertain charge with the provider's authoritative figure. Give
    either actual_usd, or input_tokens + output_tokens (priced at the request's model)."""
    req = await anyio.to_thread.run_sync(ledger.get_request, request_id)
    if not req:
        raise HTTPException(404, "Request not found")
    if body.actual_usd is not None:
        actual = metering.micros(body.actual_usd)
    elif body.input_tokens is not None and body.output_tokens is not None:
        actual = metering.cost_micros(req["model"], body.input_tokens, body.output_tokens)
    else:
        raise HTTPException(422, "Give actual_usd, or input_tokens and output_tokens")
    try:
        out = await anyio.to_thread.run_sync(lambda: ledger.correct_request(
            request_id, actual, who, body.source, body.note, body.input_tokens, body.output_tokens))
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    return {**out, "previous_usd": metering.usd(out["previous_micros"]), "actual_usd": metering.usd(out["actual_micros"]),
            "delta_usd": metering.usd(out["delta_micros"])}


@router.post("/reconcile")
async def reconcile(who: Actor = Depends(require_role("operator"))):
    expired = await anyio.to_thread.run_sync(ledger.expire_stale)
    await anyio.to_thread.run_sync(lambda: ledger.audit(None, who, "reconcile.run", None, {"expired": expired}))
    return {"expired_reservations_charged": expired}


# ------------------------------------------------------------------ operator identity (Phase 4.4)
class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)
    totp: Optional[str] = Field(default=None, max_length=16)


class MfaCodeIn(BaseModel):
    code: str = Field(min_length=6, max_length=16)


class OperatorIn(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=1, max_length=1024)
    role: Literal["viewer", "operator", "admin"]
    display_name: Optional[str] = Field(default=None, max_length=200)
    project_ids: Optional[List[str]] = Field(default=None, max_length=1000)  # null: every project


class OperatorPatch(BaseModel):
    role: Optional[Literal["viewer", "operator", "admin"]] = None
    disabled: Optional[bool] = None
    password: Optional[str] = Field(default=None, max_length=1024)
    mfa_reset: bool = False
    project_ids: Optional[List[str]] = Field(default=None, max_length=1000)  # send null to give every project


def _operator_error(exc: OperatorError):
    status = {"unknown_project": 404, "invalid_login": 401, "mfa_required": 401, "locked": 429, "not_found": 404, "exists": 409,
              "mfa_already_enabled": 409}.get(exc.code, 400)
    raise HTTPException(status, {"code": exc.code, "message": str(exc)})


@router.post("/login")
async def login(body: LoginIn):
    try:
        token, info = await anyio.to_thread.run_sync(operators.login, body.username, body.password, body.totp)
    except OperatorError as exc:
        _operator_error(exc)
    return {"token": token, **info, "note": "Send as 'Authorization: Bearer <token>'. It is not shown again."}


@router.post("/logout")
async def logout(authorization: Optional[str] = Header(default=None), who: Actor = Depends(identify)):
    if who.method != "session":
        raise HTTPException(400, "Only operator sessions can log out")
    await anyio.to_thread.run_sync(operators.logout, _bearer_token(authorization))
    await anyio.to_thread.run_sync(lambda: ledger.audit(None, who, "operator.logout", who.operator_id))
    return {"logged_out": True}


@router.get("/me")
async def me(who: Actor = Depends(identify)):
    return who.view()


@router.post("/mfa/setup")
async def mfa_setup(who: Actor = Depends(identify)):
    """Starts TOTP enrolment for the signed-in operator. The secret is shown once."""
    try:
        return await anyio.to_thread.run_sync(operators.mfa_setup, who)
    except OperatorError as exc:
        _operator_error(exc)


@router.post("/mfa/enable")
async def mfa_enable(body: MfaCodeIn, who: Actor = Depends(identify)):
    """Confirms enrolment with a current code. From then on, login needs a code."""
    try:
        return await anyio.to_thread.run_sync(operators.mfa_enable, who, body.code)
    except OperatorError as exc:
        _operator_error(exc)


@router.get("/operators")
async def list_operators(who: Actor = Depends(require_role("admin"))):
    return {"operators": await anyio.to_thread.run_sync(operators.list_operators)}


@router.post("/operators")
async def create_operator(body: OperatorIn, who: Actor = Depends(require_role("admin"))):
    try:
        return await anyio.to_thread.run_sync(lambda: operators.create_operator(
            body.username, body.password, body.role, who, body.display_name, body.project_ids))
    except OperatorError as exc:
        _operator_error(exc)


@router.patch("/operators/{operator_id}")
async def patch_operator(operator_id: str, body: OperatorPatch, who: Actor = Depends(require_role("admin"))):
    try:
        return await anyio.to_thread.run_sync(lambda: operators.update_operator(
            operator_id, who, body.role, body.disabled, body.password, body.mfa_reset,
            body.project_ids if "project_ids" in body.model_fields_set else ...))
    except OperatorError as exc:
        _operator_error(exc)


# ------------------------------------------------------------------ notifications
class ChannelIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    kind: Literal["webhook", "slack"]
    url: str = Field(min_length=8, max_length=2000)
    project_id: Optional[str] = None
    events: Optional[List[str]] = None


class ChannelPatch(BaseModel):
    enabled: Optional[bool] = None
    events: Optional[List[str]] = None


@router.get("/notifications/channels")
async def list_channels(who: Actor = Depends(require_role("admin"))):
    from app.gateway import notify
    rows = await anyio.to_thread.run_sync(notify.list_channels)
    return {"channels": [notify.view(r) for r in rows], "events": list(notify.EVENTS)}


@router.post("/notifications/channels")
async def create_channel(body: ChannelIn, who: Actor = Depends(require_role("admin"))):
    from app.gateway import notify
    try:
        out = await anyio.to_thread.run_sync(lambda: notify.create_channel(
            body.name, body.kind, body.url, body.project_id, body.events, str(who)))
    except notify.ChannelError as exc:
        raise HTTPException(400, {"code": "invalid_channel", "message": str(exc)})
    await anyio.to_thread.run_sync(lambda: ledger.audit(body.project_id, who, "notification_channel.created", out["id"],
                                                        {"kind": body.kind, "host": out["destination_host"],
                                                         "events": out["events"]}))
    return out


@router.patch("/notifications/channels/{channel_id}")
async def patch_channel(channel_id: str, body: ChannelPatch, who: Actor = Depends(require_role("admin"))):
    from app.gateway import notify
    try:
        out = await anyio.to_thread.run_sync(lambda: notify.update_channel(channel_id, body.enabled, body.events))
    except KeyError:
        raise HTTPException(404, "Channel not found")
    except notify.ChannelError as exc:
        raise HTTPException(400, {"code": "invalid_channel", "message": str(exc)})
    await anyio.to_thread.run_sync(lambda: ledger.audit(out["project_id"], who, "notification_channel.updated",
                                                        channel_id, body.model_dump(exclude_none=True)))
    return out


@router.delete("/notifications/channels/{channel_id}")
async def delete_channel(channel_id: str, who: Actor = Depends(require_role("admin"))):
    from app.gateway import notify
    if not await anyio.to_thread.run_sync(notify.delete_channel, channel_id):
        raise HTTPException(404, "Channel not found")
    await anyio.to_thread.run_sync(lambda: ledger.audit(None, who, "notification_channel.deleted", channel_id, {}))
    return {"deleted": channel_id}


@router.post("/notifications/channels/{channel_id}/test")
async def test_channel(channel_id: str, who: Actor = Depends(require_role("admin"))):
    from app.gateway import notify
    try:
        return await anyio.to_thread.run_sync(notify.send_test, channel_id)
    except KeyError:
        raise HTTPException(404, "Channel not found")


@router.get("/notifications")
async def list_notifications(channel_id: Optional[str] = None, limit: int = 100,
                             who: Actor = Depends(require_role("admin"))):
    from app.gateway import notify
    return {"notifications": await anyio.to_thread.run_sync(lambda: notify.recent(min(limit, 500), channel_id))}


# ------------------------------------------------------------------ Live Security Lab support (Phase 4.7)
@router.get("/projects")
async def list_projects(limit: int = 200, who: Actor = Depends(require_role("viewer"))):
    def _do():
        from sqlalchemy import select
        from app.gateway.db import projects
        q = select(projects.c.id, projects.c.name, projects.c.status, projects.c.provider_mode, projects.c.created_at)
        if who.project_ids is not None:
            q = q.where(projects.c.id.in_(list(who.project_ids)))
        with ledger.engine.connect() as conn:
            rows = conn.execute(q.order_by(projects.c.created_at.desc()).limit(min(limit, 1000))).mappings().all()
        return [dict(r) for r in rows]
    return {"projects": await anyio.to_thread.run_sync(_do)}


@router.get("/monitor")
async def monitor(project_id: Optional[str] = None, limit: int = 50, since: Optional[datetime] = None,
                  before: Optional[datetime] = None, agent_id: Optional[str] = None, run_id: Optional[str] = None,
                  model: Optional[str] = None, decision: Optional[Literal["ALLOW", "HOLD", "BLOCK"]] = None,
                  status: Optional[str] = None, who: Actor = Depends(require_role("viewer"))):
    """The most recent requests (all projects, or one), newest first, straight from the request log.
    Filters: agent_id, run_id, model (requested or forwarded), decision, status. since: requests created or
    completed after it (incremental polling picks up settlements); before: created before it (paging back).
    Each row carries `action`, its stage on the intervention ladder, derived from its stored decision and reasons."""
    from app.gateway.console_api import _utc, enforcement_action, monitor_query

    def _do():
        q = monitor_query(project_id, _utc(since), _utc(before), agent_id, run_id, model, decision, status,
                          max(1, min(limit, 500)))
        with ledger.engine.connect() as conn:
            rows = conn.execute(q).mappings().all()
        return [evidence.evidence_record(dict(r)) | {"overhead_ms": r["overhead_ms"],
                                                     "action": enforcement_action(r["decision"], r["reasons"])}
                for r in rows]
    return {"requests": await anyio.to_thread.run_sync(_do), "server_time": datetime.now(timezone.utc)}


@router.get("/held-runs")
async def all_held_runs(limit: int = 100, who: Actor = Depends(require_role("viewer"))):
    """Held runs across every project (the Security Lab's Human Approval queue), newest first."""
    from app.gateway import twin_link

    def _do():
        from sqlalchemy import select
        from app.gateway.db import run_predictions
        with ledger.engine.connect() as conn:
            rows = conn.execute(select(run_predictions).where(run_predictions.c.status == "held")
                                .order_by(run_predictions.c.created_at.desc()).limit(min(limit, 500))).mappings().all()
        return [{"project_id": r["project_id"], "run_id": r["run_id"], "status": r["status"],
                 "created_at": r["created_at"], "task": r["task"], "selection": r["selection"],
                 "plans": twin_link.plans_view(r["plans"])} for r in rows]
    return {"held_runs": await anyio.to_thread.run_sync(_do)}


@router.get("/approvals")
async def all_approvals(status: Optional[str] = "pending", limit: int = 100, who: Actor = Depends(require_role("viewer"))):
    def _do():
        from sqlalchemy import select
        from app.gateway.db import approvals
        q = select(approvals)
        if status:
            q = q.where(approvals.c.status == status)
        with ledger.engine.connect() as conn:
            rows = conn.execute(q.order_by(approvals.c.created_at.desc()).limit(min(limit, 500))).mappings().all()
        out = []
        for r in rows:
            v = approval_view(dict(r))
            # who asked: the run and agent of the request that triggered the hold, from the request log
            trig = ledger.get_request(r["trigger_request_id"]) if r["trigger_request_id"] else None
            v["requested_by"] = None if not trig else {"run_id": trig.get("run_id"), "parent_run_id": trig.get(
                "parent_run_id"), "agent_id": trig.get("agent_id"), "model": trig.get("requested_model") or trig.get("model")}
            this = (r["reason"] or {}).get("this_request_usd")
            v["projected_usd"] = None if this is None else round(metering.usd(r["spent_micros"]) + this, 6)
            out.append(v)
        return out
    return {"approvals": await anyio.to_thread.run_sync(_do)}


class LabRunIn(BaseModel):
    live: bool = False
    confirm_paid: bool = False
    max_usd: Optional[float] = Field(default=None, gt=0, le=0.05)
    wait: bool = False


_LAB_TASKS: set = set()


@router.get("/lab/scenarios")
async def lab_scenarios(who: Actor = Depends(require_role("viewer"))):
    from app.gateway import lab
    return {"scenarios": lab.catalog(), "live_disabled_reason": lab.live_allowed()}


@router.post("/lab/scenarios/{name}/run")
async def lab_run(name: str, body: Optional[LabRunIn] = None, who: Actor = Depends(require_role("operator"))):
    """Runs a scenario: real requests through the gateway against mock-mode lab projects. A live run (the
    Runaway Research Agent only) needs the admin role, DOW_LAB_ALLOW_LIVE=1, a live upstream with a key,
    confirm_paid=true and max_usd <= 0.05; it is audited as a paid-run approval."""
    import asyncio
    from app.gateway import lab
    body = body or LabRunIn()
    if name not in lab.SCENARIOS:
        raise HTTPException(404, "Unknown scenario")
    if body.live:
        if name != "runaway_research_agent":
            raise HTTPException(400, "Only the Runaway Research Agent has a live version; attacks always use the mock")
        if not who.can("admin"):
            await _deny(who, "start a paid live lab run")
        why = lab.live_allowed()
        if why:
            raise HTTPException(409, why)
        if not body.confirm_paid or not body.max_usd:
            raise HTTPException(400, "A live run spends real money: send confirm_paid=true and max_usd (<= 0.05)")
        await anyio.to_thread.run_sync(lambda: ledger.audit(None, who, "lab.paid_run_approved", name,
                                                            {"max_usd": body.max_usd}))
    row = await anyio.to_thread.run_sync(lambda: lab.start(name, who, live=body.live, max_usd=body.max_usd))
    if body.wait:
        await lab.execute(row["id"], who, body.live, body.max_usd)
    else:
        task = asyncio.create_task(lab.execute(row["id"], who, body.live, body.max_usd))
        _LAB_TASKS.add(task)
        task.add_done_callback(_LAB_TASKS.discard)
    return lab.jsonable_run(await anyio.to_thread.run_sync(lab.get_run, row["id"]))


@router.get("/lab/runs")
async def lab_runs_list(limit: int = 50, who: Actor = Depends(require_role("viewer"))):
    from app.gateway import lab
    runs: Any = await anyio.to_thread.run_sync(lab.list_runs, min(limit, 200))
    return {"runs": lab.jsonable_run(runs)}


@router.get("/lab/runs/{run_id}")
async def lab_run_detail(run_id: str, who: Actor = Depends(require_role("viewer"))):
    from app.gateway import lab
    r = await anyio.to_thread.run_sync(lab.get_run, run_id)
    if not r:
        raise HTTPException(404, "Lab run not found")
    return lab.jsonable_run(r)
