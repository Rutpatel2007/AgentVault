"""OpenAI-compatible endpoints: POST /v1/chat/completions and GET /v1/models.

Every request is authenticated with a project API key and authorized by the economic firewall,
which reserves its worst-case cost, BEFORE anything is sent to the provider. Blocked requests
never reach the provider, so they cost $0.

Optional headers put a request in the agent execution graph:
  X-DoW-Agent       agent name (gets its own budget, default from the project)
  X-DoW-Run         run / execution id (own budget and request cap)
  X-DoW-Parent-Run  parent run id, for sub-agents (lineage fixed at creation; ancestors are charged)
Ids are 1-128 characters of [A-Za-z0-9._:/-]. A NEW run or agent id counts against the key's
daily new-scope cap (key_daily_new_scopes), and a project can require X-DoW-Run (require_run_id).

Error responses keep the OpenAI shape ({"error": {...}}) and add error.dow: code, reason, action,
scope, observed usage, policy limit, suggested action and, for HOLD, the approval id. Secrets
(keys, provider credentials) are never included.
"""
import json
import logging
import functools
import math
import time
from typing import Any, Dict, Optional

import anyio
import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app.gateway import metering, metrics, notify
from app.gateway.config import get_settings
from app.gateway.firewall import (
    CANNOT_DISABLE_THINKING, SCOPE_ID_RE, Authorization, RequestScope, _thinks_by_default, authorize, event,
)
from app.gateway.ledger import AuthContext, Ledger, ledger, utcnow
from app.gateway.upstream import get_upstream, upstream_for  # noqa: F401 (get_upstream: used by tests and tools)

logger = logging.getLogger("dow.gateway")
router = APIRouter(tags=["gateway"])

# Mid-stream checks
KILL_CHECK_INTERVAL_S = 1.0
# Backstop for an upstream that ignores max_tokens: cut the stream once the output clearly
# exceeds the authorized cap. Lenient on purpose (chars/4, 1.5x + 64) so normal output near the
# cap is never cut by estimation error; the provider's own max_tokens is the primary limit.
OVERRUN_FACTOR = 1.5
OVERRUN_SLACK_TOKENS = 64
# /v1/dow/runs carries a short task description, never a prompt: a small fixed body limit.
RUN_BODY_LIMIT = 65_536


SUGGESTED_ACTION = {
    "budget_exceeded": "Wait for the budget window to reset, lower max_tokens, or ask an operator to raise the limit.",
    "approval_pending": "Poll GET /v1/dow/approvals/{approval_id} and retry this request once it is approved.",
    "rate_limited": "Retry after the number of seconds in the Retry-After header.",
    "request_limit_exceeded": "This run reached its request cap and may be looping. Stop it, or start a new run deliberately.",
    "scope_limit_exceeded": "This key created too many new run/agent ids today. Reuse run ids, or ask an operator to raise key_daily_new_scopes.",
    "budget_killed": "An operator stopped this scope. Contact them; retrying will not help.",
    "project_suspended": "The project is suspended. Contact the operator.",
    "unsupported_parameter": "Remove the listed parameter(s); the firewall cannot bound their cost.",
    "unpriced_tool": "Use only function tools, or ask the operator to price this tool.",
    "unpriced_content": "Send text and images only.",
    "model_not_priced": "Use a model with a configured price.",
    "model_not_allowed": "Use a model allowed for this project.",
    "reasoning_above_policy": "Lower reasoning_effort to the project's policy or omit it.",
    "run_id_required": "Send an X-DoW-Run header (the dow SDK does this for you).",
    "invalid_scope_id": "Use 1-128 characters of letters, digits and . _ : / - in X-DoW-* ids.",
    "request_too_large": "Send a smaller request body.",
    "run_child_limit_exceeded": "This run spawned its maximum number of child runs; it may be amplifying. Stop it, or ask an operator to raise the run's child_limit.",
    "run_parent_mismatch": "A run's parent is fixed when the run is created. Use a new run id for a different parent.",
    "parent_without_run": "Send X-DoW-Run with X-DoW-Parent-Run (the dow SDK does this for you).",
    "run_lineage_invalid": "Nest runs less deeply, and never make a run its own ancestor.",
    "no_admissible_plan": "No Digital Twin plan satisfies policy. An operator must approve a plan (POST /admin/projects/{project_id}/runs/{run_id}/resolve) or reject the run; poll GET /v1/dow/run-plans/{run_id}.",
    "run_plan_held": "This run is held: no admissible plan. Wait for an operator to approve a plan; poll GET /v1/dow/run-plans/{run_id}.",
    "firewall_unavailable": "Retry later. The firewall blocks requests when it cannot check budgets (fail closed).",
}


def openai_error(status: int, message: str, code: str, err_type: str = "dow_firewall",
                 headers: Optional[Dict[str, str]] = None, dow: Optional[Dict[str, Any]] = None) -> JSONResponse:
    err: Dict[str, Any] = {"message": message, "type": err_type, "code": code, "param": None}
    if err_type == "dow_firewall" or dow:
        err["dow"] = {"code": code, "reason": message, "suggested_action": SUGGESTED_ACTION.get(code), **(dow or {})}
    return JSONResponse(status_code=status, headers=headers or {}, content={"error": err})


def _dow_error_detail(a: Authorization) -> Dict[str, Any]:
    d = a.details[0] if a.details else {}
    out = {"request_id": a.request_id, "action": a.action, "scope": d.get("scope"), "observed": d.get("observed"),
           "policy": d.get("policy"), "trigger": d.get("trigger"), "by": d.get("by", "automated")}
    if a.approval_id:
        out["approval_id"] = a.approval_id
        out["suggested_action"] = SUGGESTED_ACTION["approval_pending"].replace("{approval_id}", a.approval_id)
    if a.retry_after_s is not None:
        out["retry_after_s"] = a.retry_after_s
    return out


def _bearer(request: Request) -> Optional[str]:
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.headers.get("x-api-key")


def _dow_headers(a: Authorization) -> Dict[str, str]:
    h = {"X-DoW-Request-Id": a.request_id, "X-DoW-Decision": "ALLOW" if a.allowed else ("HOLD" if a.action == "HOLD" else "BLOCK"),
         "X-DoW-Action": a.action}
    if a.interventions:
        h["X-DoW-Intervention"] = ",".join(a.interventions)
    warnings = [d["code"] for d in a.details if d.get("action") == "WARN"]
    if a.allowed and warnings:
        h["X-DoW-Warning"] = ",".join(dict.fromkeys(warnings))
    if a.approval_id:
        h["X-DoW-Approval-Id"] = a.approval_id
    if a.retry_after_s is not None:
        h["Retry-After"] = str(a.retry_after_s)
    if a.allowed:
        h["X-DoW-Max-Output-Tokens"] = str(a.max_output_tokens)
        h["X-DoW-Reserved-USD"] = f"{metering.usd(a.reserved_micros):.6f}"
        if a.headroom_after_micros is not None:
            h["X-DoW-Remaining-USD"] = f"{metering.usd(a.headroom_after_micros):.6f}"
    return h


def _priced(model: Any) -> bool:
    try:
        metering.model_prices(model.strip())
        return True
    except (AttributeError, metering.UnpricedModel):
        return False


def _forward_body(body: Dict[str, Any], a: Authorization, stream: bool,
                  cap_param: Optional[str] = None) -> Dict[str, Any]:
    fwd = dict(body)
    fwd["model"] = a.model
    if a.reasoning_effort is not None:
        fwd["reasoning_effort"] = a.reasoning_effort
    # Respect the client's choice of parameter name, unless the provider requires one (OpenAI's reasoning models
    # refuse max_tokens; max_completion_tokens also bounds their reasoning tokens).
    if cap_param == "max_completion_tokens" or "max_completion_tokens" in body:
        fwd["max_completion_tokens"] = a.max_output_tokens
        fwd.pop("max_tokens", None)
    else:
        fwd["max_tokens"] = a.max_output_tokens
    if stream:
        opts = dict(body.get("stream_options") or {})
        opts["include_usage"] = True
        fwd["stream_options"] = opts
    return fwd


def _usage_tokens(usage: Optional[Dict[str, Any]]) -> Optional[tuple]:
    """(prompt, billable output) tokens from a provider usage object, or None if it is missing or not
    trustworthy (non-integer or negative values), in which case the caller falls back to estimates."""
    if not isinstance(usage, dict):
        return None

    def _count(v):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v < 0 or v > 10**9:
            raise ValueError
        return int(math.ceil(v))

    try:
        pt, ct = _count(usage.get("prompt_tokens")), _count(usage.get("completion_tokens"))
        total = usage.get("total_tokens")
        total = None if total is None else _count(total)
    except ValueError:
        return None
    # Billable output must include hidden reasoning ("thinking") tokens. OpenAI counts them inside
    # completion_tokens; Gemini's OpenAI-compatible layer leaves them out of completion_tokens and
    # only adds them to total_tokens. Taking the larger of the two never under-counts either way.
    if total is not None:
        ct = max(ct, total - pt)
    return pt, ct


def _output_text_len(choices: Any, delta: bool) -> int:
    total = 0
    for ch in choices or []:
        part = (ch or {}).get("delta" if delta else "message") or {}
        for key in ("content", "reasoning_content", "refusal"):
            val = part.get(key)
            if isinstance(val, str):
                total += len(val)
        for tc in part.get("tool_calls") or []:
            fn = (tc or {}).get("function") or {}
            total += len(fn.get("arguments") or "") + len(fn.get("name") or "")
    return total


def _provider_meta(obj: Any) -> Dict[str, str]:
    """The response id and served model the provider returned (strings only, length-capped)."""
    out: Dict[str, str] = {}
    if isinstance(obj, dict):
        rid, model = obj.get("id"), obj.get("model")
        if isinstance(rid, str) and rid:
            out["response_id"] = rid[:200]
        if isinstance(model, str) and model:
            out["model"] = model[:200]
    return out


def _usage_numbers(usage: Any) -> Optional[Dict[str, Any]]:
    """Numbers-only copy of a provider usage object, kept as evidence: prompt/completion/total plus
    reasoning and cached token details when reported, and hidden tokens (total - prompt - completion,
    which is where Gemini's OpenAI-compatible layer reports reasoning)."""
    if not isinstance(usage, dict):
        return None

    def num(v):
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else None

    out: Dict[str, Any] = {k: usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")
                           if num(usage.get(k)) is not None}
    for parent, key in (("completion_tokens_details", "reasoning_tokens"), ("prompt_tokens_details", "cached_tokens")):
        d = usage.get(parent)
        if isinstance(d, dict) and num(d.get(key)) is not None:
            out[key] = d[key]
    if all(k in out for k in ("prompt_tokens", "completion_tokens", "total_tokens")):
        out["hidden_tokens"] = max(0, out["total_tokens"] - out["prompt_tokens"] - out["completion_tokens"])
    return out or None


def _may_reason_unbounded(a: Authorization) -> bool:
    """True when the model may have produced hidden reasoning tokens that no reservation bounds, so
    the visible output says nothing reliable about the bill."""
    if a.reasoning_reserve_tokens > 0 or not _thinks_by_default(a.model or ""):
        return False
    return not (a.reasoning_effort == "none" and not (a.model or "").startswith(CANNOT_DISABLE_THINKING))


# Settlement without authoritative usage (Phase 4.3). Order of preference:
#   1. provider usage                                      -> charged exactly
#   2. the response ended normally but carried no usage    -> documented conservative estimate:
#        input = the gateway's own count of the request, output = delivered output + reserved reasoning,
#        ONLY when hidden reasoning is bounded (otherwise the visible output proves nothing) -> else 3
#   3. anything abnormal (client left, truncated stream, provider error mid-stream, gateway cut-off,
#      unreadable response, unknown outcome)              -> the full reservation is retained (or the
#        delivered estimate if that is higher), marked uncertain until an operator corrects it from the
#        provider's billing data (POST /admin/requests/{id}/correct).
NO_USAGE_REASONS = {
    "completed": "Response ended normally but carried no usable usage block",
    "client_closed": "Client disconnected before the provider reported usage",
    "incomplete": "Upstream closed the stream without [DONE] or usage (truncated)",
    "upstream_error": "Provider connection failed before usage was reported",
    "cut_off": "Gateway stopped the stream before usage was reported",
}
NO_USAGE_CODES = {"completed": "no_provider_usage", "client_closed": "client_disconnected_before_usage",
                  "incomplete": "stream_truncated", "upstream_error": "provider_error_before_usage",
                  "cut_off": "gateway_cut_off"}


def _no_usage_basis(a: Authorization, delivered_out: int, status: str, detail: Optional[str] = None):
    """(input_tokens, output_tokens, usage_source, floor_at_reservation, uncertainty) without usage."""
    est_out = delivered_out + a.reasoning_reserve_tokens * a.choices
    unbounded = _may_reason_unbounded(a)
    estimate_ok = status == "completed" and not unbounded
    unc = {"reason": NO_USAGE_CODES.get(status, "no_provider_usage"),
           "basis": "estimate" if estimate_ok else "reservation",
           "detail": detail or NO_USAGE_REASONS.get(status), "delivered_output_tokens_est": delivered_out,
           "reasoning_reserve_tokens": a.reasoning_reserve_tokens * a.choices or None,
           "hidden_reasoning_unbounded": unbounded or None}
    unc = {k: v for k, v in unc.items() if v is not None}
    return a.est_input_tokens, est_out, ("estimated" if estimate_ok else "reserved"), not estimate_ok, unc


async def _settle(a: Authorization, *, status: str, input_tokens: int, output_tokens: int,
                  usage_source: str, upstream_status: Optional[int], release: bool = False,
                  floor_reserved: bool = False, uncertainty: Optional[Dict[str, Any]] = None,
                  provider: Optional[Dict[str, str]] = None,
                  usage_numbers: Optional[Dict[str, Any]] = None) -> Optional[int]:
    """Reconciles the reservation, finalizes the request log and writes the rest of the lifecycle
    trace. Shielded from cancellation so a client disconnect can never leave money reserved or a
    request unaccounted. Returns the charged amount (micro-USD), or None if the ledger failed."""
    with anyio.CancelScope(shield=True):
        try:
            if release:
                actual = 0
            else:
                actual = metering.cost_micros(a.model, input_tokens, output_tokens)
                if floor_reserved:
                    actual = max(actual, a.reserved_micros)
            overage = max(0, actual - a.reserved_micros)

            pricing = a.pricing
            if usage_source in ("provider", "estimated"):
                try:
                    pricing = metering.pricing_info(a.model, input_tokens)  # actual tier, from actual input
                except Exception:
                    pricing = a.pricing
            provider = provider or {}
            if not release:
                a.trace.append(event("USAGE_EXTRACTED", source=usage_source, provider_usage=usage_numbers,
                                     input_tokens=input_tokens, output_tokens=output_tokens,
                                     uncertainty=(uncertainty or {}).get("reason")))

            def _do():
                result = ledger.release(a.reservation_id) if release else ledger.settle(a.reservation_id, actual)
                events = a.trace + [event(
                    "SETTLEMENT", status=status, ledger_status=result.get("status"),
                    duplicate=result.get("duplicate"), correction_micros=result.get("correction_micros"),
                    reserved_micros=a.reserved_micros, actual_micros=actual, overage_micros=overage or None,
                    basis=usage_source, uncertainty=(uncertainty or {}).get("reason"))]
                ledger.update_request(
                    a.request_id, status=status, input_tokens=input_tokens, output_tokens=output_tokens,
                    actual_micros=actual, overage_micros=overage or None, usage_source=usage_source,
                    upstream_status=upstream_status, completed_at=utcnow(), pricing=pricing,
                    provider_response_id=provider.get("response_id"), provider_model=provider.get("model"),
                    provider_usage=usage_numbers, uncertainty=uncertainty, events=events,
                )
                a.trace.clear()

            if overage:
                # The provider billed more than the authorized worst case (e.g. hidden reasoning tokens
                # not bounded by max_tokens). It is charged in full and the budgets see it at once.
                logger.warning("Request %s cost %d micro-USD above its reservation", a.request_id, overage)

            await anyio.to_thread.run_sync(_do)
            metrics.inc("dow_settlements_total", status=status, basis=usage_source)
            metrics.inc("dow_charged_micro_usd_total", actual)
            if overage:
                metrics.inc("dow_overage_micro_usd_total", overage)
                project = await anyio.to_thread.run_sync(ledger.get_project, a.project_id)
                if project:
                    await anyio.to_thread.run_sync(notify.on_overage, a, project, overage)
            return actual
        except Exception:  # never raise from accounting into the response path; the reconciler is the backstop
            metrics.inc("dow_settlement_failures_total")
            logger.exception("Failed to settle request %s (reservation %s stays held until it expires)",
                             a.request_id, a.reservation_id)
            return None


async def _authenticate(request: Request):
    """Returns (auth, error response). A ledger/database failure is a 503, never a 500 or an allow."""
    try:
        auth: Optional[AuthContext] = await anyio.to_thread.run_sync(ledger.authenticate, _bearer(request))
    except Exception:
        logger.exception("Authentication failed: ledger unavailable (fail closed)")
        metrics.inc("dow_firewall_unavailable_total")
        return None, openai_error(503, "Economic firewall unavailable; request blocked (fail closed)",
                                  "firewall_unavailable", "server_error")
    if not auth:
        return None, openai_error(401, "Invalid or missing Denial of Wallet API key", "invalid_api_key",
                                  "invalid_request_error")
    return auth, None


async def _read_body(request: Request, limit: int) -> Optional[bytes]:
    """Reads the body, stopping as soon as it exceeds `limit` bytes (None = too large)."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        return None
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


@router.get("/v1/dow/approvals/{approval_id}")
async def approval_status(approval_id: str, request: Request):
    """Lets a client (or the dow SDK) poll an approval its own project raised. Key-authenticated."""
    auth, err = await _authenticate(request)
    if err:
        return err
    a = await anyio.to_thread.run_sync(ledger.get_approval, approval_id)
    if not a or a["project_id"] != auth.project["id"]:
        return openai_error(404, "Approval not found", "not_found", "invalid_request_error")
    return {"id": a["id"], "status": a["status"], "scope": {"type": a["scope_type"], "key": a["scope_key"],
                                                            "period": a["period"]},
            "suggested_usd": metering.usd(a["suggested_micros"]),
            "granted_usd": None if a["granted_micros"] is None else metering.usd(a["granted_micros"]),
            "grant_expires_at": a["grant_expires_at"], "expires_at": a["expires_at"],
            "blocked_requests": a["blocked_requests"]}


class _BadRequest(Exception):
    pass


@router.post("/v1/dow/runs")
async def register_run(request: Request):
    """Registers a run before its first request: the Digital Twin predicts its LLM cost and, with
    "enforce": true, the run's budget and request cap are derived from that prediction (x margin).
    Body: {"run_id", "task": {"description", "context_length", "complexity_level"}, "plan_name"?,
    "enforce"?, "margin"?}."""
    from app.gateway import twin_link
    auth, err = await _authenticate(request)
    if err:
        return err
    limit = min(get_settings().max_body_bytes, RUN_BODY_LIMIT)
    raw = await _read_body(request, limit)
    if raw is None:
        return openai_error(413, f"Request body exceeds {limit} bytes", "request_too_large", "invalid_request_error")
    try:
        try:
            body = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise _BadRequest("Request body must be JSON")
        if not isinstance(body, dict):
            raise _BadRequest("Request body must be a JSON object")
        run_id = body.get("run_id")
        task = body.get("task")
        if not isinstance(run_id, str) or not SCOPE_ID_RE.match(run_id):
            raise _BadRequest("run_id must be 1-128 characters of letters, digits and . _ : / -")
        if not isinstance(task, dict) or not isinstance(task.get("description"), str):
            raise _BadRequest("task.description is required")
        margin = float(body.get("margin", twin_link.DEFAULT_MARGIN))
        if not (1.0 <= margin <= 5.0):
            raise _BadRequest("margin must be between 1.0 and 5.0")
        pred = twin_link.predict(task, body.get("plan_name"), auth.project)
        history = await anyio.to_thread.run_sync(ledger.list_run_predictions, auth.project["id"])
        calibration = twin_link.calibrate(pred["plans"], history, task)
        project_row = await anyio.to_thread.run_sync(lambda: next(
            (b for b in ledger.list_budgets(auth.project["id"]) if b["scope_type"] == "project"
             and b.get("period", "total") == "total"), None))
        remaining = None if not project_row or project_row["limit_micros"] is None else Ledger.remaining(project_row)
        twin_link.gateway_policy_check(pred["plans"], auth.project, remaining, margin)
        sel = twin_link.select_plan(pred)
        sel["selection"]["calibration"] = calibration
        limits = twin_link.run_limits(sel, margin) if (body.get("enforce") and not sel["held"]) else None
        row = await anyio.to_thread.run_sync(lambda: ledger.register_run(
            auth.project, auth.api_key_id, run_id, task, sel, limits, margin))
    except (_BadRequest, ValueError, TypeError) as exc:
        return openai_error(400, str(exc), "invalid_request", "invalid_request_error")
    if sel["held"]:
        reason = sel["selection"]["held_reason"]
        await anyio.to_thread.run_sync(notify.on_run_held, auth.project, run_id, reason)
        return openai_error(409, reason, "no_admissible_plan", dow={
            "action": "HOLD", "run_id": run_id, "status": "held", "trigger": "twin_policy",
            "rejected_alternatives": sel["selection"]["rejected_alternatives"],
            "plans": twin_link.plans_view(row["plans"]), "scope": {"type": "run", "key": run_id, "period": "total"},
            "by": "automated"})
    return _run_view(row)


def _run_view(row: Dict[str, Any]) -> Dict[str, Any]:
    from app.gateway import twin_link
    return {"run_id": row["run_id"], "status": row["status"], "plan_name": row["plan_name"], "model": row["model"],
            "predicted_usd": metering.usd(row["predicted_micros"]), "range_usd": [metering.usd(row["lower_micros"]),
                                                                                  metering.usd(row["upper_micros"])],
            "expected_llm_calls": row["expected_llm_calls"], "enforced": row["enforced"],
            "run_limit_usd": None if row["run_limit_micros"] is None else metering.usd(row["run_limit_micros"]),
            "run_request_limit": row["run_request_limit"],
            "selection": row["selection"], "plans": twin_link.plans_view(row["plans"]),
            "resolution": row.get("resolution"), "resolved_by": row.get("resolved_by"),
            "note": "Prediction covers LLM calls through this gateway only (tool costs are not observed)."}


@router.get("/v1/dow/run-plans/{run_id:path}")
async def run_plan(run_id: str, request: Request):
    """The stored Digital Twin plan of a registered run, including whether it is held for an operator
    (status held -> open after approval, or rejected). Key-authenticated; own project only. The SDK polls it."""
    auth, err = await _authenticate(request)
    if err:
        return err
    row = await anyio.to_thread.run_sync(ledger.get_run_prediction, auth.project["id"], run_id)
    if not row:
        return openai_error(404, "Run was not registered", "not_found", "invalid_request_error")
    return _run_view(row)


@router.post("/v1/dow/runs/{run_id}/complete")
async def complete_run(run_id: str, request: Request):
    auth, err = await _authenticate(request)
    if err:
        return err
    row = await anyio.to_thread.run_sync(ledger.complete_run, auth.project["id"], run_id)
    if not row:
        return openai_error(404, "Run was not registered", "not_found", "invalid_request_error")
    return {"run_id": run_id, "status": row["status"], "predicted_usd": metering.usd(row["predicted_micros"]),
            "actual_usd": metering.usd(row["actual_micros"]), "actual_requests": row["actual_requests"]}


def tree_view(t: Dict[str, Any]) -> Dict[str, Any]:
    """A run tree with micro-USD amounts converted to USD (amounts in micro-USD are kept too)."""
    def conv(d):
        if isinstance(d, dict):
            out = {}
            for k, v in d.items():
                out[k] = conv(v)
                if k.endswith("_micros") and isinstance(v, int):
                    out[k[:-7] + "_usd"] = metering.usd(v)
            return out
        if isinstance(d, list):
            return [conv(x) for x in d]
        return d
    return conv(t)


@router.get("/v1/dow/runs/{run_id:path}")
async def run_summary(run_id: str, request: Request):
    """Cost roll-up of a run and its child runs (own, children, subtree total, per agent), from the
    persisted request log. Key-authenticated; only runs of the key's own project."""
    auth, err = await _authenticate(request)
    if err:
        return err
    tree = await anyio.to_thread.run_sync(ledger.run_tree, auth.project["id"], run_id)
    if tree is None:
        return openai_error(404, "Run not found", "not_found", "invalid_request_error")
    return tree_view(tree)


REQUEST_FIELDS = ("id", "created_at", "completed_at", "decision", "status", "agent_id", "run_id", "parent_run_id",
                  "requested_model", "model", "provider_model", "provider_response_id", "execution_mode", "stream",
                  "est_input_tokens", "max_output_tokens", "input_tokens", "output_tokens", "usage_source",
                  "uncertainty", "intervention", "reasons", "approval_id", "upstream_status", "overhead_ms",
                  "provider_usage", "pricing")


@router.get("/v1/dow/requests/{request_id}")
async def own_request(request_id: str, request: Request):
    """The ledger record and lifecycle trace of one of the calling key's project's requests (SDK usage
    inspection). No prompts or completions are stored, so none are returned; other projects' ids are 404."""
    auth, err = await _authenticate(request)
    if err:
        return err
    r = await anyio.to_thread.run_sync(ledger.get_request, request_id)
    if not r or r["project_id"] != auth.project["id"]:
        return openai_error(404, "Request not found", "not_found", "invalid_request_error")
    out = {k: r.get(k) for k in REQUEST_FIELDS}
    for k in ("reserved_micros", "actual_micros", "overage_micros"):
        out[k] = r.get(k)
        out[k[:-7] + "_usd"] = None if r.get(k) is None else metering.usd(r[k])
    events = await anyio.to_thread.run_sync(ledger.list_request_events, request_id)
    out["trace"] = [{"seq": e["seq"], "stage": e["stage"], "at": e["at"], "data": e["data"]} for e in events]
    return JSONResponse(content=json.loads(json.dumps(out, default=str)))


@router.get("/v1/dow/budget")
async def own_budget(request: Request):
    """The calling key's project budgets and the key's own budgets: limit, spent, reserved, remaining (USD)."""
    auth, err = await _authenticate(request)
    if err:
        return err
    rows = await anyio.to_thread.run_sync(ledger.list_budgets, auth.project["id"])

    def view(b):
        rem = Ledger.remaining(b)
        return {"scope": {"type": b["scope_type"], "key": b["scope_key"], "period": b.get("period") or "total"},
                "status": b["status"], "limit_usd": None if b["limit_micros"] is None else metering.usd(Ledger.effective_limit(b)),
                "spent_usd": metering.usd(Ledger.effective_spent(b)), "reserved_usd": metering.usd(b["reserved_micros"]),
                "remaining_usd": None if rem is None else metering.usd(rem), "request_count": b["request_count"],
                "request_limit": b["request_limit"]}
    mine = [view(b) for b in rows if b["scope_type"] == "project" or
            (b["scope_type"] == "key" and b["scope_key"] == auth.api_key_id)]
    return {"project_id": auth.project["id"], "api_key_id": auth.api_key_id, "project_status": auth.project["status"],
            "provider_mode": auth.project.get("provider_mode"), "budgets": mine}


@router.get("/v1/models")
async def list_models(request: Request):
    auth, err = await _authenticate(request)
    if err:
        return err
    if not auth:
        return openai_error(401, "Invalid or missing Denial of Wallet API key", "invalid_api_key", "invalid_request_error")
    priced = sorted(metering.ProviderPricingConfig.LLM_PRICING)
    allowed = auth.project.get("allowed_models") or priced
    return {"object": "list", "data": [{"id": m, "object": "model", "owned_by": "dow"} for m in allowed if m in priced]}


def _outcome(status: int) -> str:
    """A bounded label for a provider HTTP status: the statuses operators alert on by name, else the class."""
    if status < 400:
        return "ok"
    return f"http_{status}" if status in (400, 401, 403, 404, 429, 500, 502, 503, 504) else f"http_{status // 100}xx"


@router.post("/v1/chat/completions")
async def chat_completions(request: Request):
    t0 = time.perf_counter()
    trace = [event("RECEIVED", path="/v1/chat/completions")]
    auth, err = await _authenticate(request)
    if err:
        return err
    trace.append(event("AUTHENTICATED", project_id=auth.project["id"], api_key_id=auth.api_key_id))
    limit = get_settings().max_body_bytes
    raw = await _read_body(request, limit)
    if raw is None:
        return openai_error(413, f"Request body exceeds {limit} bytes", "request_too_large", "invalid_request_error")
    try:
        body = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return openai_error(400, "Request body must be JSON", "invalid_request", "invalid_request_error")
    if not isinstance(body, dict):
        return openai_error(400, "Request body must be a JSON object", "invalid_request", "invalid_request_error")

    # Mock-mode (lab) projects can never reach a real provider. Otherwise the model picks the provider (DOW_PROVIDERS).
    upstream = upstream_for(auth.project, body.get("model"))
    # An unpriced or missing model is refused by the firewall below (400) whichever upstream it would have used.
    if not upstream.configured and _priced(body.get("model")):
        which = f"provider '{upstream.provider}'" if upstream.provider else "the upstream (DOW_UPSTREAM_API_KEY)"
        return openai_error(503, f"Gateway has no provider key configured for {which}",
                            "upstream_not_configured", "server_error")

    # Only a JSON boolean is accepted, so the gateway and the provider cannot disagree about whether a response
    # streams (settlement differs between the two paths).
    if body.get("stream") is not None and not isinstance(body.get("stream"), bool):
        return openai_error(400, "stream must be true or false", "invalid_request", "invalid_request_error")
    stream = bool(body.get("stream"))
    scope = RequestScope(
        agent_id=(request.headers.get("x-dow-agent") or None),
        run_id=(request.headers.get("x-dow-run") or None),
        parent_run_id=(request.headers.get("x-dow-parent-run") or None),
    )
    trace[0]["data"].update(bytes=len(raw), stream=stream)
    try:
        a = await anyio.to_thread.run_sync(functools.partial(
            authorize, ledger, auth, body, scope, stream, trace=trace, execution_mode=upstream.mode))
    except Exception:
        logger.exception("Authorization failed; blocking request (fail closed)")
        metrics.inc("dow_firewall_unavailable_total")
        return openai_error(503, "Economic firewall unavailable; request blocked (fail closed)",
                            "firewall_unavailable", "server_error")
    metrics.inc("dow_decisions_total", action=a.action, code=(a.error_code or "blocked") if not a.allowed else "ok")
    if not a.allowed or any(d.get("code") == "budget_warning" for d in a.details):
        await anyio.to_thread.run_sync(notify.on_decision, a, auth.project)
    if not a.allowed:
        return openai_error(a.http_status, "; ".join(a.reasons), a.error_code or "blocked",
                            headers=_dow_headers(a), dow=_dow_error_detail(a))

    fwd = _forward_body(body, a, stream, upstream.output_cap_param)
    overhead_s = time.perf_counter() - t0
    metrics.observe("dow_gateway_overhead_seconds", overhead_s)
    overhead_ms = int(overhead_s * 1000)
    await anyio.to_thread.run_sync(lambda: ledger.update_request(a.request_id, overhead_ms=overhead_ms))
    headers = _dow_headers(a)
    headers["X-DoW-Overhead-Ms"] = str(overhead_ms)

    a.trace.append(event("PROVIDER_FORWARDED", mode=upstream.mode, model=fwd.get("model"),
                         max_tokens=fwd.get("max_tokens"), reasoning_effort=fwd.get("reasoning_effort"),
                         n=fwd.get("n"), stream=stream,
                         include_usage=bool((fwd.get("stream_options") or {}).get("include_usage")) or None))
    t_fwd = time.perf_counter()
    try:
        resp = await upstream.send(upstream.build_chat_request(fwd), stream=stream)
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        # Never reached the provider: nothing can have been billed.
        a.trace.append(event("PROVIDER_ERROR", phase="connect", error=exc.__class__.__name__))
        metrics.inc("dow_upstream_outcomes_total", outcome="connect_error")
        await _settle(a, status="upstream_error", input_tokens=0, output_tokens=0, usage_source="none",
                      upstream_status=None, release=True)
        return openai_error(502, f"Upstream unreachable: {exc.__class__.__name__}", "upstream_unreachable",
                            "server_error", headers)
    except httpx.HTTPError as exc:
        # Reached the provider but the outcome is unknown: assume the worst case was billed.
        a.trace.append(event("PROVIDER_ERROR", phase="request", error=exc.__class__.__name__))
        metrics.inc("dow_upstream_outcomes_total", outcome="request_error")
        await _settle(a, status="upstream_error", input_tokens=a.est_input_tokens,
                      output_tokens=a.authorized_output_tokens, usage_source="reserved",
                      upstream_status=None, floor_reserved=True,
                      uncertainty={"reason": "provider_outcome_unknown", "basis": "reservation",
                                   "detail": f"Request reached the provider but failed ({exc.__class__.__name__}); "
                                             "it may have been billed"})
        return openai_error(502, f"Upstream failed: {exc.__class__.__name__}", "upstream_error", "server_error", headers)

    metrics.observe("dow_provider_latency_seconds", time.perf_counter() - t_fwd, stream=str(stream).lower())
    metrics.inc("dow_upstream_outcomes_total", outcome=_outcome(resp.status_code))
    if resp.status_code >= 400:
        raw = await resp.aread()
        await resp.aclose()
        a.trace.append(event("PROVIDER_RESPONSE", http_status=resp.status_code,
                             latency_ms=int((time.perf_counter() - t_fwd) * 1000)))
        # Provider error statuses are not billed by the provider (assumption recorded in docs/ledger.md).
        await _settle(a, status="upstream_error", input_tokens=0, output_tokens=0, usage_source="none",
                      upstream_status=resp.status_code, release=True)
        try:
            content = json.loads(raw)
        except ValueError:
            content = {"error": {"message": raw.decode("utf-8", "replace")[:2000], "type": "upstream_error",
                                 "code": "upstream_error", "param": None}}
        return JSONResponse(status_code=resp.status_code, content=content, headers=headers)

    if not stream:
        return await _complete_non_stream(a, resp, headers, t_fwd)
    a.trace.append(event("PROVIDER_RESPONSE", http_status=resp.status_code, stream=True,
                         latency_ms=int((time.perf_counter() - t_fwd) * 1000)))
    return StreamingResponse(_relay_stream(a, resp, body), media_type="text/event-stream",
                             headers={**headers, "Cache-Control": "no-cache"})


async def _complete_non_stream(a: Authorization, resp: httpx.Response, headers: Dict[str, str],
                               t_fwd: Optional[float] = None):
    latency = int((time.perf_counter() - t_fwd) * 1000) if t_fwd else None
    try:
        data = resp.json()
        if not isinstance(data, dict):
            raise ValueError
    except ValueError:
        a.trace.append(event("PROVIDER_RESPONSE", http_status=resp.status_code, latency_ms=latency, valid_json=False))
        await _settle(a, status="upstream_error", input_tokens=a.est_input_tokens,
                      output_tokens=a.authorized_output_tokens, usage_source="reserved",
                      upstream_status=resp.status_code, floor_reserved=True,
                      uncertainty={"reason": "invalid_provider_response", "basis": "reservation",
                                   "detail": "Provider returned a response that is not a JSON object"})
        return openai_error(502, "Upstream returned invalid JSON", "upstream_error", "server_error", headers)
    meta = _provider_meta(data)
    a.trace.append(event("PROVIDER_RESPONSE", http_status=resp.status_code, latency_ms=latency,
                         response_id=meta.get("response_id"), provider_model=meta.get("model")))
    numbers = _usage_numbers(data.get("usage"))
    usage = _usage_tokens(data.get("usage"))
    unc, floor = None, False
    if usage:
        in_tok, out_tok, source = usage[0], usage[1], "provider"
    else:
        delivered = metering.tokens_from_text("x" * _output_text_len(data.get("choices"), delta=False))
        detail = "Provider usage block was present but invalid" if data.get("usage") is not None else None
        in_tok, out_tok, source, floor, unc = _no_usage_basis(a, delivered, "completed", detail)
    actual = await _settle(a, status="completed", input_tokens=in_tok, output_tokens=out_tok, usage_source=source,
                           upstream_status=resp.status_code, floor_reserved=floor, uncertainty=unc,
                           provider=meta, usage_numbers=numbers)
    if actual is None:
        actual = metering.cost_micros(a.model, in_tok, out_tok)
    headers = {**headers, "X-DoW-Actual-USD": f"{metering.usd(actual):.6f}", "X-DoW-Usage-Source": source}
    return JSONResponse(status_code=resp.status_code, content=data, headers=headers)


def _sse(payload: Dict[str, Any]) -> str:
    return f"data: {json.dumps(payload)}\n\n"


async def _relay_stream(a: Authorization, resp: httpx.Response, client_body: Dict[str, Any]):
    client_wants_usage = bool((client_body.get("stream_options") or {}).get("include_usage"))
    authorized_out = a.max_output_tokens * a.choices
    overrun_limit = int(authorized_out * OVERRUN_FACTOR) + OVERRUN_SLACK_TOKENS
    out_chars = 0
    meta: Dict[str, Any] = {}
    usage, raw_usage = None, None
    status, cut_reason, provider_error = "client_closed", None, None
    last_check = time.monotonic()
    try:
        try:
            async for line in resp.aiter_lines():
                if line.startswith("data:"):
                    data = line[5:].strip()
                    if data == "[DONE]":
                        status = "completed"
                        yield "data: [DONE]\n\n"
                        break
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        chunk = None
                    if isinstance(chunk, dict):
                        if not meta:
                            meta = _provider_meta(chunk)
                        if chunk.get("usage"):
                            parsed = _usage_tokens(chunk["usage"])
                            if parsed:
                                usage, raw_usage = parsed, chunk["usage"]
                            if not client_wants_usage and not chunk.get("choices"):
                                continue  # usage-only chunk the client did not ask for
                        out_chars += _output_text_len(chunk.get("choices"), delta=True)
                        if math.ceil(out_chars / 4) > overrun_limit:
                            cut_reason = (f"Output exceeded the authorized cap of {authorized_out} tokens "
                                          f"(upstream ignored max_tokens)")
                            break
                    yield line + "\n\n"
                elif line.strip():
                    yield line + "\n"  # event:/id:/comment lines, passed through
                now = time.monotonic()
                if now - last_check >= KILL_CHECK_INTERVAL_S:
                    last_check = now
                    alive, why = await anyio.to_thread.run_sync(ledger.scope_alive, a.project_id, a.budget_ids)
                    if not alive:
                        cut_reason = f"Kill switch: {why}"
                        break
            else:
                # Upstream closed without [DONE]. With a usage block the provider still reported what it
                # billed; without one the stream was truncated and the output is unknown.
                status = "completed" if usage else "incomplete"
        except httpx.HTTPError as exc:  # provider read timeout / connection reset mid-stream
            provider_error, status = exc.__class__.__name__, "upstream_error"
        if cut_reason:
            status = "cut_off"
            yield _sse({"error": {"message": f"Denial of Wallet stopped this stream: {cut_reason}",
                                  "type": "dow_firewall", "code": "stream_cut_off", "param": None}})
            yield "data: [DONE]\n\n"
        elif status == "upstream_error":
            yield _sse({"error": {"message": f"Upstream provider failed mid-stream ({provider_error}); the "
                                             "response is incomplete", "type": "upstream_error",
                                  "code": "upstream_stream_error", "param": None}})
            yield "data: [DONE]\n\n"
        elif status == "incomplete":
            yield _sse({"error": {"message": "Upstream provider ended the stream early; the response is incomplete",
                                  "type": "upstream_error", "code": "upstream_stream_incomplete", "param": None}})
            yield "data: [DONE]\n\n"
    finally:
        with anyio.CancelScope(shield=True):
            await resp.aclose()  # closing the upstream connection stops generation at the provider
            delivered = metering.tokens_from_text("x" * out_chars)
            if status == "client_closed":
                a.trace.append(event("CLIENT_DISCONNECTED", delivered_output_tokens_est=delivered))
            elif status == "upstream_error":
                a.trace.append(event("PROVIDER_ERROR", phase="stream", error=provider_error,
                                     delivered_output_tokens_est=delivered))
            elif status == "incomplete":
                a.trace.append(event("STREAM_INCOMPLETE", delivered_output_tokens_est=delivered))
            unc, floor = None, False
            if usage:
                in_tok, out_tok, source = usage[0], usage[1], "provider"
            else:
                in_tok, out_tok, source, floor, unc = _no_usage_basis(
                    a, delivered, status, f"{NO_USAGE_REASONS['cut_off']}: {cut_reason}" if cut_reason else None)
            if cut_reason:
                trigger = "kill_switch" if cut_reason.startswith("Kill switch") else "output_overrun"
                detail = {"code": "stream_cut_off", "message": cut_reason, "action": "BLOCK",
                          "trigger": trigger, "scope": None, "observed": {"output_tokens_est": math.ceil(out_chars / 4)},
                          "policy": {"authorized_output_tokens": authorized_out}, "by": "automated",
                          "at": utcnow().isoformat()}
                a.trace.append(event("STREAM_CUT", trigger=trigger, reason=cut_reason,
                                     delivered_output_tokens_est=delivered))
                await anyio.to_thread.run_sync(lambda: ledger.update_request(
                    a.request_id, reasons=(a.details or []) + [detail]))
            await _settle(a, status=status, input_tokens=in_tok, output_tokens=out_tok, usage_source=source,
                          upstream_status=resp.status_code, floor_reserved=floor, uncertainty=unc,
                          provider=meta, usage_numbers=_usage_numbers(raw_usage))
