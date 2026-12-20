"""Pre-execution authorization for gateway requests (the economic firewall on real traffic).

Deterministic and fail closed: an unpriced model, an unpriced parameter or tool, a missing budget
row or a ledger error all end in BLOCK. Gemini analysis is never consulted here; it stays
advisory-only.

Graduated intervention, in the order the firewall tries them:
  ALLOW      the worst case fits every budget in scope
  WARN       allowed, but a budget has passed the project's warn_at_pct (header + log, no change)
  THROTTLE   the key's per-minute request rate is used up (429 + Retry-After; nothing is charged)
  CLAMP      max_tokens is shrunk to what the budget can still pay for (>= min_output_tokens)
  DOWNGRADE  opt-in: the request is routed to the project's configured cheaper model
  HOLD       the budget is exhausted and the project has an approval workflow: an approval request
             is raised for an operator; the client gets 402 approval_pending and may retry once
             it is approved. The gateway cannot pause an HTTP request; the caller waits.
  BLOCK      refused before the provider is called; costs $0

Every decision carries structured reasons: trigger, scope, observed values, policy, action, time and
whether it was automated."""
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from app.gateway import metering
from app.gateway.config import get_settings
from app.gateway.evidence import gateway_identity
from app.gateway.ledger import AuthContext, Ledger, new_id, utcnow, window_end

# Request parameters the gateway knows how to price or that do not change cost. Anything else is
# refused: a parameter the gateway does not understand can change what the provider bills
# (built-in search tools, audio output, cached content, thinking configuration, priority tiers).
ALLOWED_PARAMS = {
    "model", "messages", "max_tokens", "max_completion_tokens", "n", "stream", "stream_options",
    "temperature", "top_p", "stop", "presence_penalty", "frequency_penalty", "seed", "response_format",
    "tools", "tool_choice", "parallel_tool_calls", "functions", "function_call", "user", "logprobs",
    "top_logprobs", "logit_bias", "reasoning_effort",
}
ALLOWED_STREAM_OPTIONS = {"include_usage"}
ALLOWED_CONTENT_PARTS = {"text", "image_url"}
SCOPE_ID_RE = re.compile(r"^[A-Za-z0-9._:/\-]{1,128}$")

# reasoning_effort -> Gemini 2.5 thinking budget (tokens), from Google's OpenAI-compatibility docs
# (https://ai.google.dev/gemini-api/docs/openai). "minimal" is mapped to the low budget: the docs'
# table row for it was not legible, so the larger plausible value is used (over-reserve, not under).
EFFORT_RANK = {"none": 0, "minimal": 1, "low": 2, "medium": 3, "high": 4}
GEMINI_25_THINKING_BUDGET = {"none": 0, "minimal": 1024, "low": 1024, "medium": 8192, "high": 24576}
# Per the same docs, reasoning cannot be turned off for these. Confirmed live on 2026-12-08: gemini-3.5-flash-lite
# with reasoning_effort=none still billed 57 hidden reasoning tokens. Gemini 4 documents no minimal or off level.
CANNOT_DISABLE_THINKING = ("gemini-2.5-pro", "gemini-3", "gemini-4")


@dataclass
class Authorization:
    allowed: bool
    request_id: str
    project_id: str = ""
    http_status: int = 200
    error_code: Optional[str] = None
    reasons: List[str] = field(default_factory=list)
    details: List[Dict[str, Any]] = field(default_factory=list)  # structured reasons
    action: str = "ALLOW"  # ALLOW | WARN | THROTTLE | CLAMP | DOWNGRADE | HOLD | BLOCK
    model: Optional[str] = None
    requested_model: Optional[str] = None
    est_input_tokens: int = 0
    max_output_tokens: int = 0
    reasoning_reserve_tokens: int = 0
    reasoning_effort: Optional[str] = None
    choices: int = 1
    reserved_micros: int = 0
    reservation_id: Optional[str] = None
    budget_ids: List[str] = field(default_factory=list)
    interventions: List[str] = field(default_factory=list)
    headroom_after_micros: Optional[int] = None
    approval_id: Optional[str] = None
    retry_after_s: Optional[int] = None
    pricing: Optional[Dict[str, Any]] = None
    error_extra: Dict[str, Any] = field(default_factory=dict)
    # Lifecycle trace (Phase 4.3): events not yet written, and the upstream's execution mode.
    trace: List[Dict[str, Any]] = field(default_factory=list)
    execution_mode: Optional[str] = None

    @property
    def authorized_output_tokens(self) -> int:
        """Billable output the reservation covers (visible output + reserved hidden reasoning)."""
        return (self.max_output_tokens + self.reasoning_reserve_tokens) * self.choices


@dataclass
class RequestScope:
    agent_id: Optional[str] = None
    run_id: Optional[str] = None
    parent_run_id: Optional[str] = None


def reason(code: str, message: str, action: str, *, trigger: str, scope: Optional[Dict[str, Any]] = None,
           observed: Optional[Dict[str, Any]] = None, policy: Optional[Dict[str, Any]] = None,
           by: str = "automated") -> Dict[str, Any]:
    return {"code": code, "message": message, "action": action, "trigger": trigger, "scope": scope,
            "observed": observed, "policy": policy, "by": by, "at": utcnow().isoformat()}


def _scope_of(b: Dict[str, Any]) -> Dict[str, Any]:
    return {"type": b["scope_type"], "key": b["scope_key"], "period": b.get("period") or "total"}


def _budget_observed(b: Dict[str, Any], amount: int) -> Dict[str, Any]:
    return {"spent_usd": metering.usd(Ledger.effective_spent(b)), "reserved_usd": metering.usd(b["reserved_micros"]),
            "this_request_usd": metering.usd(amount), "request_count": b.get("request_count")}


def _budget_policy(b: Dict[str, Any]) -> Dict[str, Any]:
    lim = Ledger.effective_limit(b)
    return {"limit_usd": None if lim is None else metering.usd(lim), "request_limit": b.get("request_limit"),
            "extension_usd": metering.usd(Ledger.active_extension(b)) or None, "status": b.get("status")}


def _block(request_id: str, status: int, code: str, message: str, *, trigger: str,
           action: str = "BLOCK", detail: Optional[Dict[str, Any]] = None, **kw) -> Authorization:
    d = detail or reason(code, message, action, trigger=trigger)
    return Authorization(allowed=False, request_id=request_id, http_status=status, error_code=code,
                         reasons=[message], details=[d], action=action, **kw)


_GW = gateway_identity()


def event(stage: str, **data) -> Dict[str, Any]:
    """One lifecycle trace event (written to dow_request_events). Data must be JSON-serializable."""
    return {"stage": stage, "at": utcnow(), "data": {k: v for k, v in data.items() if v is not None} or None}


def authorize(ledger: Ledger, auth: AuthContext, body: Dict[str, Any], scope: RequestScope,
              stream: bool, trace: Optional[List[Dict[str, Any]]] = None,
              execution_mode: Optional[str] = None) -> Authorization:
    request_id = new_id("req")
    project = auth.project
    model = body.get("model")
    events = list(trace or [])
    decision = _decide(ledger, project, body, scope, request_id, auth.api_key_id)
    decision.project_id = project["id"]
    decision.execution_mode = execution_mode
    events.append(event("POLICY_EVALUATED", action=decision.action, allowed=decision.allowed,
                        code=decision.error_code, requested_model=model if isinstance(model, str) else None,
                        model=decision.model, interventions=decision.interventions or None,
                        max_output_tokens=decision.max_output_tokens or None,
                        reasoning_reserve_tokens=decision.reasoning_reserve_tokens or None,
                        reasoning_effort=decision.reasoning_effort, est_input_tokens=decision.est_input_tokens or None))
    if decision.allowed:
        events.append(event("RESERVATION_CREATED", reservation_id=decision.reservation_id,
                            reserved_micros=decision.reserved_micros, budget_ids=decision.budget_ids))
    else:
        events.append(event("HELD" if decision.action == "HOLD" else "BLOCKED", http_status=decision.http_status,
                            code=decision.error_code, approval_id=decision.approval_id))
    base = dict(
        id=request_id, project_id=project["id"], api_key_id=auth.api_key_id,
        agent_id=_loggable(scope.agent_id), run_id=_loggable(scope.run_id), parent_run_id=_loggable(scope.parent_run_id),
        model=(decision.model or (model if isinstance(model, str) else None) or "")[:200] or None,
        stream=stream, est_input_tokens=decision.est_input_tokens or None,
        max_output_tokens=decision.max_output_tokens or None,
        intervention=",".join(decision.interventions) or None, pricing=decision.pricing,
        approval_id=decision.approval_id, execution_mode=execution_mode, events=events,
        requested_model=(model[:200] if isinstance(model, str) else None),
        gateway_version=_GW["version"], gateway_commit=_GW["commit"], gateway_instance=_GW["instance"],
    )
    if decision.allowed:
        try:
            ledger.log_request(**base, decision="ALLOW", reasons=decision.details or None, status="in_flight",
                               reserved_micros=decision.reserved_micros)
        except Exception:
            # The request will be refused (fail closed), so give its reservation back at once instead of leaving
            # it held until the reconciler charges it in full. If even that fails, the reconciler still does.
            try:
                ledger.release(decision.reservation_id)
            except Exception:  # noqa: BLE001
                pass
            raise
    else:
        ledger.log_request(**base, decision="HOLD" if decision.action == "HOLD" else "BLOCK",
                           reasons=decision.details, status="blocked", reserved_micros=0, actual_micros=0)
    return decision


def _check_lineage(ledger: Ledger, project: Dict[str, Any], scope: RequestScope,
                   request_id: str) -> Optional[Authorization]:
    """Refuses a parent-run header that would change or break a run's persisted lineage."""
    from app.gateway.ledger import MAX_RUN_DEPTH
    parent, run = scope.parent_run_id, scope.run_id
    if not parent:
        return None
    if not run:
        return _block(request_id, 400, "parent_without_run", "X-DoW-Parent-Run needs an X-DoW-Run header too",
                      trigger="validation")
    if parent == run:
        return _block(request_id, 400, "run_lineage_invalid", "A run cannot be its own parent", trigger="validation")
    existing = ledger.run_row(project["id"], run)
    if existing is not None and existing["parent_key"] != parent:
        msg = (f"Run '{run}' was created with parent {existing['parent_key']!r}; its parent cannot change "
               f"(got {parent!r})")
        return _block(request_id, 400, "run_parent_mismatch", msg, trigger="validation",
                      detail=reason("run_parent_mismatch", msg, "BLOCK", trigger="validation",
                                    scope={"type": "run", "key": run, "period": "total"},
                                    observed={"parent_run": parent}, policy={"parent_run": existing["parent_key"]}))
    if existing is None:
        try:
            depth = len(ledger.run_ancestors(project["id"], parent)) + 1
        except ValueError as exc:
            return _block(request_id, 400, "run_lineage_invalid", str(exc), trigger="validation")
        if depth > MAX_RUN_DEPTH:
            return _block(request_id, 400, "run_lineage_invalid",
                          f"Run '{run}' would be nested {depth + 1} levels deep (maximum {MAX_RUN_DEPTH + 1})",
                          trigger="validation")
    return None


def _loggable(v: Optional[str]) -> Optional[str]:
    return v[:200] if isinstance(v, str) else None


# ---------------------------------------------------------------- request validation
def _validate_body(body: Dict[str, Any]) -> Optional[Tuple[int, str, str]]:
    unknown = sorted(k for k in body if k not in ALLOWED_PARAMS)
    if unknown:
        return 400, "unsupported_parameter", (
            f"Parameter(s) {', '.join(repr(k) for k in unknown[:5])} are not supported by the cost firewall: "
            f"their cost cannot be bounded before the call (e.g. provider search tools, audio output, cached "
            f"content, thinking configuration). Remove them or ask the operator to support them.")
    so = body.get("stream_options")
    if so is not None and (not isinstance(so, dict) or set(so) - ALLOWED_STREAM_OPTIONS):
        return 400, "unsupported_parameter", "stream_options may only contain 'include_usage'"
    tools = body.get("tools")
    if tools is not None:
        if not isinstance(tools, list):
            return 400, "invalid_request", "'tools' must be a list"
        for t in tools:
            if not isinstance(t, dict) or t.get("type") != "function":
                kind = t.get("type") if isinstance(t, dict) else type(t).__name__
                return 400, "unpriced_tool", (
                    f"Tool type '{kind}' is not allowed: only 'function' tools (run by your own code) can be "
                    f"bounded by the firewall. Provider-run tools such as search grounding are billed separately.")
    for msg in body.get("messages") or []:
        if not isinstance(msg, dict):
            return 400, "invalid_request", "Each message must be an object"
        content = msg.get("content")
        if isinstance(content, list):
            for part in content:
                ptype = part.get("type") if isinstance(part, dict) else None
                if ptype not in ALLOWED_CONTENT_PARTS:
                    return 400, "unpriced_content", (
                        f"Message content part type '{ptype}' is not supported: audio, file and other inputs are "
                        f"priced differently from text and cannot be bounded before the call.")
    return None


def _validate_scope(scope: RequestScope) -> Optional[str]:
    for name, val in (("X-DoW-Agent", scope.agent_id), ("X-DoW-Run", scope.run_id),
                      ("X-DoW-Parent-Run", scope.parent_run_id)):
        if val is not None and not SCOPE_ID_RE.match(val):
            return f"{name} must be 1-128 characters of letters, digits and . _ : / -"
    return None


def _reasoning(project: Dict[str, Any], body: Dict[str, Any], model: str):
    """Returns (effective effort to forward or None, reserved reasoning tokens per choice, interventions,
    error message or None)."""
    policy = project.get("reasoning_effort")
    client = body.get("reasoning_effort")
    interventions: List[str] = []
    if client is not None and client not in EFFORT_RANK:
        return None, 0, interventions, f"reasoning_effort must be one of {', '.join(EFFORT_RANK)}"
    effective = client
    if policy:
        if client is not None and EFFORT_RANK[client] > EFFORT_RANK[policy]:
            return None, 0, interventions, (f"reasoning_effort '{client}' is above this project's policy "
                                            f"'{policy}'")
        if client is None:
            effective = policy
            interventions.append("reasoning_effort_enforced")
    if effective in ("none", "minimal") and model.startswith(CANNOT_DISABLE_THINKING):
        effective = "low"  # the provider cannot turn thinking off for this model: reserve for the lowest level
        interventions.append("reasoning_effort_raised_to_low")
    if project.get("reasoning_reserve_tokens") is not None:
        reserve = int(project["reasoning_reserve_tokens"])
    elif effective is not None and model.startswith("gemini-2.5"):
        reserve = GEMINI_25_THINKING_BUDGET[effective]
    else:
        reserve = 0
    return effective, reserve, interventions, None


# ---------------------------------------------------------------- decision
def _decide(ledger: Ledger, project: Dict[str, Any], body: Dict[str, Any], scope: RequestScope,
            request_id: str, api_key_id: Optional[str] = None) -> Authorization:
    if project.get("status") != "active":
        return _block(request_id, 403, "project_suspended", f"Project is {project.get('status')}",
                      trigger="project_status")

    model = body.get("model")
    if not isinstance(model, str) or not model.strip():
        return _block(request_id, 400, "invalid_request", "'model' is required", trigger="validation")
    model = model.strip()
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        return _block(request_id, 400, "invalid_request", "'messages' must be a non-empty list", trigger="validation")
    bad = _validate_body(body)
    if bad:
        return _block(request_id, bad[0], bad[1], bad[2], trigger="validation")
    bad_scope = _validate_scope(scope)
    if bad_scope:
        return _block(request_id, 400, "invalid_scope_id", bad_scope, trigger="validation")
    if project.get("require_run_id") and not scope.run_id:
        return _block(request_id, 400, "run_id_required",
                      "This project requires an X-DoW-Run header on every request (require_run_id)",
                      trigger="scope_policy")

    allowed_models = project.get("allowed_models")
    if allowed_models and model not in allowed_models:
        return _block(request_id, 403, "model_not_allowed", f"Model '{model}' is not allowed for this project",
                      trigger="model_policy")
    try:
        metering.model_prices(model)
    except metering.UnpricedModel as exc:
        return _block(request_id, 400, "model_not_priced", str(exc), trigger="pricing")

    try:
        n = int(body.get("n") or 1)
        requested = metering.requested_output_cap(body)
    except (TypeError, ValueError):
        return _block(request_id, 400, "invalid_request", "'n' and 'max_tokens' must be integers", trigger="validation")
    if n < 1 or n > 16:
        return _block(request_id, 400, "invalid_request", "'n' must be between 1 and 16", trigger="validation")
    if requested is not None and requested < 1:
        return _block(request_id, 400, "invalid_request", "'max_tokens' must be positive", trigger="validation")

    effort, think, interventions, err = _reasoning(project, body, model)
    if err:
        return _block(request_id, 400, "reasoning_above_policy" if "policy" in err else "invalid_request", err,
                      trigger="reasoning_policy")

    if requested is None:
        cap = int(project["default_max_output_tokens"])
        interventions.append("max_tokens_defaulted")
    elif requested > int(project["max_output_tokens"]):
        cap = int(project["max_output_tokens"])
        interventions.append("max_tokens_capped_by_policy")
    else:
        cap = requested

    est_in = metering.estimate_input_tokens(body)
    common = dict(est_input_tokens=est_in, choices=n, requested_model=model, reasoning_effort=effort,
                  reasoning_reserve_tokens=think)

    # Run lineage (Phase 4.5): a run's parent is fixed when the run is created and its ancestors' budgets
    # are charged for every request in the subtree, whether or not later requests repeat the header.
    blocked = _check_lineage(ledger, project, scope, request_id)
    if blocked is not None:
        blocked.model, blocked.max_output_tokens = model, cap
        for k, v in common.items():
            setattr(blocked, k, v)
        return blocked

    # Scope creation limit: a NEW run or agent id is counted against the key's daily cap before its
    # budget row exists, so rotating ids cannot mint unlimited fresh run budgets.
    if api_key_id:
        claims: List[Tuple[str, Optional[str], Optional[str]]] = [("agent", scope.agent_id, None)]
        if scope.parent_run_id:
            claims.append(("run", scope.parent_run_id, None))  # a new parent is created (and counted) first
        claims.append(("run", scope.run_id, scope.parent_run_id))
        for stype, skey, parent in claims:
            if not skey:
                continue
            ok, key_day = ledger.claim_new_scope(project, api_key_id, stype, skey, parent)
            if not ok and key_day.get("scope_type") == "run":
                lim = key_day.get("child_limit") if key_day.get("child_limit") is not None else project.get("run_child_limit")
                msg = (f"Run '{key_day['scope_key']}' already created {key_day['child_count']} child runs (limit {lim}); "
                       f"'{skey}' would be another")
                return _block(request_id, 429, "run_child_limit_exceeded", msg, trigger="run_fanout",
                              detail=reason("run_child_limit_exceeded", msg, "BLOCK", trigger="run_fanout",
                                            scope=_scope_of(key_day),
                                            observed={"child_runs": key_day["child_count"], "attempted": skey},
                                            policy={"child_limit": lim}),
                              model=model, max_output_tokens=cap, **common)
            if not ok:
                lim = key_day.get("child_limit") if key_day.get("child_limit") is not None \
                    else project.get("key_daily_new_scopes")
                msg = (f"API key has created {key_day['child_count']} new run/agent scopes today (limit {lim}); "
                       f"'{skey}' would be another")
                return _block(request_id, 429, "scope_limit_exceeded", msg, trigger="scope_rotation",
                              detail=reason("scope_limit_exceeded", msg, "BLOCK", trigger="scope_rotation",
                                            scope={"type": "key", "key": api_key_id, "period": "day"},
                                            observed={"new_scopes_today": key_day["child_count"], "attempted": f"{stype}:{skey}"},
                                            policy={"key_daily_new_scopes": lim}),
                              model=model, max_output_tokens=cap, **common)

    rows = ledger.scope_budgets(project, "project", "")
    if api_key_id:
        rows += ledger.scope_budgets(project, "key", api_key_id)
    if scope.agent_id:
        rows += ledger.scope_budgets(project, "agent", scope.agent_id)
    rollup: List[Dict[str, Any]] = []
    if scope.run_id:
        rows += ledger.scope_budgets(project, "run", scope.run_id, parent_key=scope.parent_run_id)
        try:
            rollup = ledger.run_ancestors(project["id"], scope.run_id)
        except ValueError as exc:
            return _block(request_id, 400, "run_lineage_invalid", str(exc), trigger="validation",
                          model=model, max_output_tokens=cap, **common)

    # A held (no admissible Digital Twin plan) or killed scope refuses before any headroom arithmetic, so the
    # client sees why (and a held run is never turned into an approval request or a clamp).
    for b in rows + rollup:
        if b.get("status") == "held":
            msg = (f"Run '{b['scope_key']}' is held: the Digital Twin found no admissible plan and an operator "
                   f"has not approved one. Nothing is forwarded until then.")
            return _block(request_id, 409, "run_plan_held", msg, trigger="twin_policy", action="HOLD",
                          detail=reason("run_plan_held", msg, "HOLD", trigger="twin_policy", scope=_scope_of(b),
                                        policy=_budget_policy(b)),
                          model=model, max_output_tokens=cap, interventions=interventions, **common)
        if b.get("status") not in (None, "active"):
            msg = Ledger.explain_refusal(b, 0)
            return _block(request_id, 403, "budget_killed", msg, trigger="kill_switch",
                          detail=reason("budget_killed", msg, "BLOCK", trigger="kill_switch", scope=_scope_of(b),
                                        policy=_budget_policy(b)),
                          model=model, max_output_tokens=cap, interventions=interventions, **common)

    def worst_for(m: str, out_cap: int) -> int:
        return metering.cost_micros(m, est_in, (out_cap + think) * n)

    worst = worst_for(model, cap)
    headroom = Ledger.headroom(rows + rollup)
    details: List[Dict[str, Any]] = []
    action = "ALLOW"
    if headroom is not None and worst > headroom:
        tight = min((r for r in rows + rollup if r["limit_micros"] is not None), key=Ledger.remaining)
        affordable = metering.max_output_tokens_for(model, est_in, headroom) // n - think
        downgrade = (project.get("downgrade_models") or {}).get(model)
        if project.get("allow_clamp") and affordable >= int(project["min_output_tokens"]):
            old = cap
            cap = min(cap, affordable)
            worst = worst_for(model, cap)
            interventions.append("max_tokens_clamped_to_budget")
            action = "CLAMP"
            details.append(reason("max_tokens_clamped_to_budget",
                                  f"max_tokens lowered from {old} to {cap} to fit the remaining budget", "CLAMP",
                                  trigger="budget_headroom", scope=_scope_of(tight),
                                  observed={"remaining_usd": metering.usd(headroom), "worst_case_usd": metering.usd(worst_for(model, old))},
                                  policy={"min_output_tokens": project["min_output_tokens"]}))
        elif (downgrade and _downgrade_ok(project, downgrade) and _same_provider(model, downgrade)
              and worst_for(downgrade, cap) <= headroom):
            details.append(reason("model_downgraded", f"Model '{model}' replaced by '{downgrade}' to fit the remaining budget",
                                  "DOWNGRADE", trigger="budget_headroom", scope=_scope_of(tight),
                                  observed={"remaining_usd": metering.usd(headroom), "worst_case_usd": metering.usd(worst)},
                                  policy={"downgrade_models": {model: downgrade}}))
            model = downgrade
            worst = worst_for(model, cap)
            interventions.append("model_downgraded")
            action = "DOWNGRADE"
        else:
            return _refuse_budget(ledger, project, request_id, api_key_id, tight, worst, model, cap, interventions, common)

    try:
        pricing = metering.pricing_info(model, est_in)
    except Exception:
        pricing = None
    result = ledger.reserve(project["id"], request_id, rows, worst, get_settings().reservation_ttl_s, rollup_rows=rollup)
    if not result.ok:
        failed = result.failed_scope or {}
        if failed.get("status") == "held":
            msg = (f"Run '{failed['scope_key']}' is held: the Digital Twin found no admissible plan and an operator "
                   f"has not approved one. Nothing is forwarded until then.")
            return _block(request_id, 409, "run_plan_held", msg, trigger="twin_policy", action="HOLD",
                          detail=reason("run_plan_held", msg, "HOLD", trigger="twin_policy", scope=_scope_of(failed),
                                        policy=_budget_policy(failed)),
                          model=model, max_output_tokens=cap, interventions=interventions, pricing=pricing, **common)
        if failed.get("status") not in (None, "active"):
            msg = result.reason or "Budget is killed"
            return _block(request_id, 403, "budget_killed", msg, trigger="kill_switch",
                          detail=reason("budget_killed", msg, "BLOCK", trigger="kill_switch", scope=_scope_of(failed),
                                        policy=_budget_policy(failed)),
                          model=model, max_output_tokens=cap, interventions=interventions, pricing=pricing, **common)
        if failed.get("request_limit") is not None and failed.get("request_count", 0) + 1 > failed["request_limit"]:
            if (failed.get("period") or "total") == "minute":
                now = utcnow()
                retry = max(1, int((window_end("minute", now) - now).total_seconds()) + 1)
                msg = (f"API key used its {failed['request_limit']} requests for this minute; retry in {retry}s")
                return _block(request_id, 429, "rate_limited", msg, trigger="request_rate", action="THROTTLE",
                              detail=reason("rate_limited", msg, "THROTTLE", trigger="request_rate", scope=_scope_of(failed),
                                            observed={"requests_this_minute": failed["request_count"]},
                                            policy={"key_requests_per_minute": failed["request_limit"]}),
                              retry_after_s=retry, model=model, max_output_tokens=cap, interventions=interventions,
                              pricing=pricing, **common)
            msg = result.reason or "Request limit reached"
            return _block(request_id, 429, "request_limit_exceeded", msg, trigger="request_count",
                          detail=reason("request_limit_exceeded", msg, "BLOCK", trigger="request_count",
                                        scope=_scope_of(failed), observed={"request_count": failed["request_count"]},
                                        policy={"request_limit": failed["request_limit"]}),
                          model=model, max_output_tokens=cap, interventions=interventions, pricing=pricing, **common)
        return _refuse_budget(ledger, project, request_id, api_key_id, failed, worst, model, cap, interventions, common,
                              pricing=pricing)

    warn_pct = project.get("warn_at_pct")
    if warn_pct:
        for r in rows:
            lim = Ledger.effective_limit(r)
            if lim:
                used = Ledger.effective_spent(r) + r["reserved_micros"] + worst
                if used * 100 >= lim * warn_pct:
                    if action == "ALLOW":
                        action = "WARN"
                    details.append(reason("budget_warning",
                                          f"{_scope_label(r)} is at {used * 100 // lim}% of its limit", "WARN",
                                          trigger="budget_usage", scope=_scope_of(r),
                                          observed={"committed_usd": metering.usd(used)},
                                          policy={"limit_usd": metering.usd(lim), "warn_at_pct": warn_pct}))
    if think == 0 and effort is None and _thinks_by_default(model):
        details.append(reason("reasoning_not_reserved",
                              f"'{model}' thinks by default and no reasoning policy is set: hidden reasoning "
                              f"tokens are not covered by this reservation and are billed at settlement",
                              "WARN", trigger="reasoning_policy", policy={"reasoning_effort": None}))
    return Authorization(
        allowed=True, request_id=request_id, max_output_tokens=cap, reserved_micros=worst,
        reservation_id=result.reservation_id, budget_ids=[r["id"] for r in rows + rollup],
        interventions=interventions, details=details, action=action, model=model, pricing=pricing,
        headroom_after_micros=None if headroom is None else headroom - worst, **common,
    )


def _thinks_by_default(model: str) -> bool:
    # Google's thinking docs list 2.5 Flash-Lite as "Off" by default; the other 2.5, 3.x and 4 models think.
    return model.startswith(("gemini-2.5", "gemini-3", "gemini-4")) and not model.startswith("gemini-2.5-flash-lite")


def _downgrade_ok(project: Dict[str, Any], target: str) -> bool:
    allowed = project.get("allowed_models")
    if allowed and target not in allowed:
        return False
    try:
        metering.model_prices(target)
    except metering.UnpricedModel:
        return False
    return True


def _same_provider(model: str, target: str) -> bool:
    """A downgrade must stay with the provider that serves the requested model: the replacement request would
    otherwise go to another company, under another key and data agreement, without the client asking."""
    from app.gateway import providers
    return providers.routed_provider(model) == providers.routed_provider(target)


def _scope_label(b: Dict[str, Any]) -> str:
    who = "project" if b["scope_type"] == "project" else f"{b['scope_type']} '{b['scope_key']}'"
    per = b.get("period") or "total"
    return ("" if per == "total" else {"day": "Daily ", "month": "Monthly ", "minute": "Per-minute "}[per]) + \
        ("budget for " if per != "total" else "Budget for ") + who


def _refuse_budget(ledger: Ledger, project, request_id, api_key_id, b, worst, model, cap, interventions, common,
                   pricing=None) -> Authorization:
    b = {**b}
    msg = Ledger.explain_refusal(b, worst)
    approval = None
    try:
        approval = ledger.raise_approval(project, b, worst, request_id, api_key_id,
                                         {"message": msg, "scope": _scope_of(b), "this_request_usd": metering.usd(worst)})
    except Exception:  # never let the approval queue turn a refusal into an allow or a 5xx
        approval = None
    observed = _budget_observed(b, worst)
    policy = _budget_policy(b)
    if approval:
        hold_msg = (f"{msg}. Approval request {approval['id']} is pending; retry after an operator approves it "
                    f"(up to ${metering.usd(project['approval_max_extension_micros']):.2f} extension).")
        return Authorization(
            allowed=False, request_id=request_id, http_status=402, error_code="approval_pending", reasons=[hold_msg],
            details=[reason("approval_pending", hold_msg, "HOLD", trigger="budget_exhausted", scope=_scope_of(b),
                            observed=observed, policy=policy)],
            action="HOLD", approval_id=approval["id"], model=model, max_output_tokens=cap,
            interventions=interventions, pricing=pricing, **common)
    return _block(request_id, 402, "budget_exceeded", msg, trigger="budget_exhausted",
                  detail=reason("budget_exceeded", msg, "BLOCK", trigger="budget_exhausted", scope=_scope_of(b),
                                observed=observed, policy=policy),
                  model=model, max_output_tokens=cap, interventions=interventions, pricing=pricing, **common)
