"""dow_sdk: the Python client for the Denial of Wallet gateway.

  from dow_sdk import DoW
  dow = DoW("http://localhost:8000", os.environ["DOW_API_KEY"])
  with dow.run("job-42"), dow.agent("researcher"):
      reply = dow.chat(model="gemini-2.5-flash-lite", messages=[...], max_tokens=200)
  print(dow.last.actual_usd, dow.last.action)

What it does:
  1. Scope propagation: requests inside `with dow.run(...)` / `with dow.agent(...)` carry X-DoW-Run, X-DoW-Agent and
     (for nested runs) X-DoW-Parent-Run. Works for `dow.chat`, `dow.stream` and any OpenAI SDK call made through
     `dow.openai()`. Ids live in contextvars (follow asyncio tasks; threads need contextvars.copy_context()).
  2. Typed errors: every gateway refusal raises a DoWError subclass (BudgetExceeded, ApprovalPending, RateLimited,
     PolicyViolation, RunHeld, AuthenticationError, GatewayUnavailable, ProviderError) carrying code, reason, action,
     scope, observed usage, policy limit, suggested action, approval id, retry-after and request id. Errors are
     never swallowed: anything the SDK cannot complete raises.
  3. Usage inspection: `dow.last` describes the latest response (decision, reserved/actual USD, usage source,
     warnings, request id); `dow.request(id)` returns the gateway's ledger record of one of your requests;
     `dow.budget()` the project's and this key's budgets; `dow.run_summary()` a run tree's spend.
  4. Streaming: `dow.stream(...)` yields chunks, settles at the gateway, and raises StreamInterrupted if the gateway
     cut the stream (kill switch, overrun) or the provider failed mid-stream.
  5. HOLD: `dow.call(fn)` waits for an operator approval and retries ONCE; with retry_rate_limited=True it also
     honours one Retry-After. `dow.wait_for_plan(run_id)` waits for an operator to release a held run.

It is not a framework integration (no LangChain/LlamaIndex adapters): any framework that accepts an OpenAI client
or an httpx client can use dow.openai() / dow.http_client.
"""
import contextvars
import json
import logging
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Optional, TypeVar

import httpx

__all__ = ["DoW", "DoWError", "AuthenticationError", "BudgetExceeded", "ApprovalPending", "ApprovalTimeout",
           "ApprovalRejected", "RateLimited", "PolicyViolation", "RunHeld", "GatewayUnavailable", "ProviderError",
           "StreamInterrupted", "CallInfo", "as_dow_error"]
__version__ = "1.0.0rc1"

logger = logging.getLogger("dow_sdk")
T = TypeVar("T")
_run: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("dow_run", default=None)
_parent: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("dow_parent_run", default=None)
_agent: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("dow_agent", default=None)


# ----------------------------------------------------------------------------------------------------- errors
@dataclass
class DoWError(Exception):
    status: int
    code: str
    reason: str
    action: Optional[str] = None
    scope: Optional[Dict[str, Any]] = None
    observed: Optional[Dict[str, Any]] = None
    policy: Optional[Dict[str, Any]] = None
    suggested_action: Optional[str] = None
    approval_id: Optional[str] = None
    retry_after_s: Optional[int] = None
    request_id: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    def __str__(self) -> str:
        return f"[{self.status} {self.code}] {self.reason}" + (f" -> {self.suggested_action}" if self.suggested_action else "")

    @classmethod
    def from_response(cls, status: int, body: Any, headers: Optional[Dict[str, str]] = None) -> "DoWError":
        err = (body or {}).get("error", {}) if isinstance(body, dict) else {}
        if not isinstance(err, dict):
            err = {"message": str(err)}
        if not err and isinstance(body, dict) and "detail" in body:
            err = {"message": str(body["detail"]), "code": "error"}
        dow = err.get("dow") or {}
        headers = {k.lower(): v for k, v in (headers or {}).items()}
        retry = dow.get("retry_after_s") or headers.get("retry-after")
        code = err.get("code") or ("invalid_api_key" if status == 401 else "error")
        kind = _error_class(status, code) if cls is DoWError else cls
        try:
            retry_s = int(retry) if retry else None
        except (TypeError, ValueError):
            retry_s = None
        return kind(status=status, code=code, reason=err.get("message") or str(body)[:500],
                    action=dow.get("action"), scope=dow.get("scope"), observed=dow.get("observed"),
                    policy=dow.get("policy"), suggested_action=dow.get("suggested_action"),
                    approval_id=dow.get("approval_id") or headers.get("x-dow-approval-id"),
                    retry_after_s=retry_s, request_id=dow.get("request_id") or headers.get("x-dow-request-id"), raw=err)


class AuthenticationError(DoWError):
    """401: missing, invalid or revoked API key."""


class BudgetExceeded(DoWError):
    """A budget, request cap, child-run cap or new-scope cap refused the request (or an operator killed the scope)."""


class ApprovalPending(DoWError):
    """HOLD: the budget is exhausted and an operator approval was requested (approval_id). Use dow.call()."""


class ApprovalTimeout(DoWError):
    pass


class ApprovalRejected(DoWError):
    """The operator rejected (or let expire) the approval this call waited for."""


class RateLimited(DoWError):
    """THROTTLE: the key's per-minute request rate is used up; retry_after_s says when to retry."""


class PolicyViolation(DoWError):
    """The request is not allowed as sent (unpriced parameter/tool/content, model not allowed, bad scope id...)."""


class RunHeld(DoWError):
    """The Digital Twin found no admissible plan for the run; an operator must approve one (dow.wait_for_plan)."""


class GatewayUnavailable(DoWError):
    """The gateway could not check budgets (fail closed) or has no provider configured. Retry later."""


class ProviderError(DoWError):
    """The provider failed or was unreachable; the gateway settled the reservation conservatively."""


class StreamInterrupted(DoWError):
    """A stream ended with an error event (gateway cut-off, provider failure or truncation)."""


_CODES = {
    BudgetExceeded: {"budget_exceeded", "budget_killed", "request_limit_exceeded", "run_child_limit_exceeded",
                     "scope_limit_exceeded", "project_suspended"},
    ApprovalPending: {"approval_pending"},
    RateLimited: {"rate_limited"},
    RunHeld: {"no_admissible_plan", "run_plan_held"},
    GatewayUnavailable: {"firewall_unavailable", "upstream_not_configured"},
    ProviderError: {"upstream_unreachable", "upstream_error", "upstream_stream_error", "upstream_stream_incomplete"},
    PolicyViolation: {"unsupported_parameter", "unpriced_tool", "unpriced_content", "model_not_priced",
                      "model_not_allowed", "reasoning_above_policy", "run_id_required", "invalid_scope_id",
                      "run_parent_mismatch", "parent_without_run", "run_lineage_invalid", "request_too_large",
                      "invalid_request"},
}


def _error_class(status: int, code: str):
    if status == 401 or code == "invalid_api_key":
        return AuthenticationError
    for kind, codes in _CODES.items():
        if code in codes:
            return kind
    if status >= 500:
        return ProviderError
    return DoWError


def as_dow_error(exc: BaseException) -> Optional[DoWError]:
    """Converts an OpenAI SDK APIStatusError (or a DoWError) into a typed DoWError, else None."""
    if isinstance(exc, DoWError):
        return exc
    resp = getattr(exc, "response", None)
    status = getattr(exc, "status_code", None)
    if resp is not None and status is not None:
        try:
            body = resp.json()
        except Exception:  # noqa: BLE001
            body = {}
        return DoWError.from_response(status, body, {k.lower(): v for k, v in resp.headers.items()})
    return None


# ----------------------------------------------------------------------------------------------- usage info
@dataclass
class CallInfo:
    """What the gateway said about one response (from its X-DoW-* headers)."""
    request_id: Optional[str]
    status: int
    decision: Optional[str]
    action: Optional[str]
    interventions: List[str]
    warnings: List[str]
    reserved_usd: Optional[float]
    actual_usd: Optional[float]
    remaining_usd: Optional[float]
    usage_source: Optional[str]
    max_output_tokens: Optional[int]
    approval_id: Optional[str]
    overhead_ms: Optional[int]

    @classmethod
    def from_headers(cls, status: int, h: httpx.Headers) -> "CallInfo":
        def f(name):
            v = h.get(name)
            try:
                return float(v) if v is not None else None
            except ValueError:
                return None

        def i(name):
            v = f(name)
            return int(v) if v is not None else None
        return cls(request_id=h.get("x-dow-request-id"), status=status, decision=h.get("x-dow-decision"),
                   action=h.get("x-dow-action"), interventions=[x for x in (h.get("x-dow-intervention") or "").split(",") if x],
                   warnings=[x for x in (h.get("x-dow-warning") or "").split(",") if x], reserved_usd=f("x-dow-reserved-usd"),
                   actual_usd=f("x-dow-actual-usd"), remaining_usd=f("x-dow-remaining-usd"),
                   usage_source=h.get("x-dow-usage-source"), max_output_tokens=i("x-dow-max-output-tokens"),
                   approval_id=h.get("x-dow-approval-id"), overhead_ms=i("x-dow-overhead-ms"))


def _inject(request: httpx.Request) -> None:
    for header, var in (("X-DoW-Run", _run), ("X-DoW-Parent-Run", _parent), ("X-DoW-Agent", _agent)):
        val = var.get()
        if val and header not in request.headers:
            request.headers[header] = val


class DoW:
    def __init__(self, base_url: str, api_key: str, *, transport: Optional[httpx.BaseTransport] = None,
                 timeout: float = 120.0):
        if not api_key:
            raise ValueError("api_key is required (a dow_sk_ project key)")
        self.base_url = base_url.rstrip("/")
        if not self.base_url.endswith("/v1"):
            self.base_url += "/v1"
        self._key = api_key
        self.last: Optional[CallInfo] = None
        self.http_client = httpx.Client(transport=transport, timeout=timeout,
                                        event_hooks={"request": [_inject], "response": [self._record]})

    def __enter__(self) -> "DoW":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _record(self, response: httpx.Response) -> None:
        if response.request.url.path.endswith(("/chat/completions",)):
            self.last = CallInfo.from_headers(response.status_code, response.headers)

    # ---------------------------------------------------------------- scope propagation
    @contextmanager
    def run(self, run_id: Optional[str] = None, *, task: Optional[Dict[str, Any]] = None, enforce: bool = False,
            margin: Optional[float] = None, plan_name: Optional[str] = None) -> Iterator[str]:
        """All requests inside the block carry this run id (and the enclosing run as parent).
        With `task`, the run is first registered with the gateway's Digital Twin (RunHeld is raised if no plan
        is admissible); with `enforce`, its budget is derived from the prediction. The run is marked complete
        on exit; a failure to complete it is raised unless the block itself raised (then it is logged)."""
        rid = run_id or f"run-{uuid.uuid4().hex[:12]}"
        if task is not None:
            self.register_run(rid, task, enforce=enforce, margin=margin, plan_name=plan_name)
        parent_token = _parent.set(_run.get())
        run_token = _run.set(rid)
        failed = False
        try:
            yield rid
        except BaseException:
            failed = True
            raise
        finally:
            _run.reset(run_token)
            _parent.reset(parent_token)
            if task is not None:
                try:
                    self.complete_run(rid)
                except DoWError as exc:
                    if not failed:
                        raise
                    logger.warning("Could not mark run %s complete after an error: %s", rid, exc)

    @contextmanager
    def agent(self, name: str) -> Iterator[str]:
        token = _agent.set(name)
        try:
            yield name
        finally:
            _agent.reset(token)

    @staticmethod
    def current_run() -> Optional[str]:
        """The run id requests in this context are attributed to (None outside a `dow.run()` block)."""
        return _run.get()

    # ---------------------------------------------------------------- Digital Twin runs
    def register_run(self, run_id: str, task: Dict[str, Any], *, enforce: bool = False, margin: Optional[float] = None,
                     plan_name: Optional[str] = None) -> Dict[str, Any]:
        """Registers a run before its first request. The gateway stores the Digital Twin's plans and selection and,
        with enforce, derives the run's budget from it. Raises RunHeld if no plan is admissible."""
        body: Dict[str, Any] = {"run_id": run_id, "task": task, "enforce": enforce}
        if margin is not None:
            body["margin"] = margin
        if plan_name:
            body["plan_name"] = plan_name
        return self._post("/dow/runs", body)

    def run_plan(self, run_id: str) -> Dict[str, Any]:
        """The stored plan of a registered run (status held | open | completed | rejected)."""
        return self._get(f"/dow/run-plans/{run_id}")

    def wait_for_plan(self, run_id: str, timeout_s: float = 900, poll_s: float = 5,
                      sleep: Callable[[float], None] = time.sleep) -> Dict[str, Any]:
        """Waits until an operator resolves a held run. Returns the plan if approved; raises RunHeld if it is
        rejected, ApprovalTimeout if still held after timeout_s."""
        deadline = time.monotonic() + timeout_s
        while True:
            st = self.run_plan(run_id)
            if st["status"] == "rejected":
                raise RunHeld(status=409, code="run_rejected", reason=f"An operator rejected run {run_id}",
                              raw={"run": st})
            if st["status"] != "held":
                return st
            if time.monotonic() >= deadline:
                raise ApprovalTimeout(status=409, code="plan_timeout",
                                      reason=f"Run {run_id} still held after {timeout_s}s")
            sleep(poll_s)

    def complete_run(self, run_id: str) -> Dict[str, Any]:
        """Marks a registered run complete; returns predicted vs gateway-measured actual cost."""
        return self._post(f"/dow/runs/{run_id}/complete", {})

    def run_summary(self, run_id: Optional[str] = None) -> Dict[str, Any]:
        """Cost roll-up of a run and its child runs from the gateway's persisted request log: own spend,
        children's spend, subtree total, per-agent split and the run budget. Defaults to the current run."""
        rid = run_id or _run.get()
        if not rid:
            raise ValueError("No run id given and no current run")
        return self._get(f"/dow/runs/{rid}")

    # ---------------------------------------------------------------- calls
    def openai(self, **kw):
        """An OpenAI client that talks to the gateway with this key and propagates DoW scopes. Its errors are
        openai.APIStatusError; convert with DoW.as_error(exc). Retries are off so a refusal is not re-sent."""
        from openai import OpenAI
        kw.setdefault("max_retries", 0)
        return OpenAI(base_url=self.base_url, api_key=self._key, http_client=self.http_client, **kw)

    def chat(self, **body) -> Dict[str, Any]:
        """One chat completion (OpenAI request shape). Raises a typed DoWError on refusal or provider failure."""
        if body.get("stream"):
            raise ValueError("Use dow.stream() for streaming")
        return self._post("/chat/completions", body)

    def stream(self, **body) -> Iterator[Dict[str, Any]]:
        """Streams a chat completion; yields each chunk (dict). The final usage chunk is yielded too when the
        gateway forwards it (stream_options.include_usage). Raises a typed DoWError if the request is refused, and
        StreamInterrupted if the stream ends with an error event. dow.last is set when the stream starts."""
        body = {**body, "stream": True}
        with self.http_client.stream("POST", f"{self.base_url}/chat/completions", json=body, headers=self._auth()) as r:
            if r.status_code >= 400:
                r.read()
                raise DoWError.from_response(r.status_code, _json(r), dict(r.headers))
            for line in r.iter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    return
                try:
                    chunk = json.loads(data)
                except ValueError:
                    continue
                if isinstance(chunk, dict) and "error" in chunk:
                    e = chunk["error"] if isinstance(chunk["error"], dict) else {"message": str(chunk["error"])}
                    raise StreamInterrupted(status=r.status_code, code=e.get("code") or "stream_error",
                                            reason=e.get("message") or "stream ended with an error",
                                            request_id=r.headers.get("x-dow-request-id"), raw=e)
                yield chunk
            raise StreamInterrupted(status=r.status_code, code="stream_ended_without_done",
                                    reason="The stream ended without [DONE]", request_id=r.headers.get("x-dow-request-id"))

    def call(self, fn: Callable[[], T], *, wait_s: float = 900, poll_s: float = 5, retry_rate_limited: bool = False,
             max_retry_after_s: float = 60, sleep: Callable[[float], None] = time.sleep) -> T:
        """Runs fn(). If the gateway HOLDs it for approval, waits for the operator and retries ONCE after approval
        (ApprovalRejected if rejected or expired). With retry_rate_limited, a THROTTLE answer is retried once after
        its Retry-After (up to max_retry_after_s). Every other error is raised unchanged."""
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            err = as_dow_error(exc)
            if err is None:
                raise
            if isinstance(err, RateLimited) and retry_rate_limited:
                wait = min(float(err.retry_after_s or 1), max_retry_after_s)
                sleep(wait)
                return fn()
            if err.code != "approval_pending" or not err.approval_id:
                if err is not exc:
                    raise err from exc
                raise
            st = self.wait_for_approval(err.approval_id, wait_s, poll_s, sleep)
            if st["status"] != "approved":
                raise ApprovalRejected(status=err.status, code=f"approval_{st['status']}",
                                       reason=f"Approval {err.approval_id} was {st['status']}", approval_id=err.approval_id,
                                       request_id=err.request_id, raw=err.raw) from exc
            return fn()

    # ---------------------------------------------------------------- approvals and usage
    def approval_status(self, approval_id: str) -> Dict[str, Any]:
        return self._get(f"/dow/approvals/{approval_id}")

    def wait_for_approval(self, approval_id: str, timeout_s: float = 900, poll_s: float = 5,
                          sleep: Callable[[float], None] = time.sleep) -> Dict[str, Any]:
        deadline = time.monotonic() + timeout_s
        while True:
            st = self.approval_status(approval_id)
            if st["status"] != "pending":
                return st
            if time.monotonic() >= deadline:
                raise ApprovalTimeout(status=402, code="approval_timeout",
                                      reason=f"Approval {approval_id} still pending after {timeout_s}s",
                                      approval_id=approval_id)
            sleep(poll_s)

    def request(self, request_id: str) -> Dict[str, Any]:
        """The gateway's ledger record of one of this project's requests: decision, reservation, settled cost,
        usage source, provider response id, uncertainty and lifecycle trace (no prompts, no completions)."""
        return self._get(f"/dow/requests/{request_id}")

    def budget(self) -> Dict[str, Any]:
        """The project's budgets and this key's budgets (limit, spent, reserved, remaining)."""
        return self._get("/dow/budget")

    # ---------------------------------------------------------------- internals
    def _auth(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self._key}"}

    def _post(self, path: str, body: Dict[str, Any]) -> Dict[str, Any]:
        r = self.http_client.post(f"{self.base_url}{path}", json=body, headers=self._auth())
        if r.status_code >= 400:
            raise DoWError.from_response(r.status_code, _json(r), dict(r.headers))
        return r.json()

    def _get(self, path: str) -> Dict[str, Any]:
        r = self.http_client.get(f"{self.base_url}{path}", headers=self._auth())
        if r.status_code >= 400:
            raise DoWError.from_response(r.status_code, _json(r), dict(r.headers))
        return r.json()

    def close(self) -> None:
        self.http_client.close()


def _json(r: httpx.Response) -> Any:
    try:
        return r.json()
    except ValueError:
        return {"error": {"message": r.text[:500], "code": "error"}}


DoW.as_error = staticmethod(as_dow_error)  # type: ignore[attr-defined]
