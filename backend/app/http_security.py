"""HTTP hardening shared by every route: security headers, body-size limits for non-gateway routes, a login rate
limit, a generic error handler that never leaks internals, request ids, and structured logs with secret
redaction. The gateway's own pre-execution checks (auth, budgets, policies) live in app/gateway; nothing here
replaces them."""
import json
import logging
import re
import sys
import threading
import time
import uuid
from collections import defaultdict, deque
from typing import Deque, Dict

from fastapi import FastAPI

from app.gateway.config import GatewaySettings

logger = logging.getLogger("dow.http")

# Anything that looks like a credential is masked in every log line, whatever logged it.
SECRET_PATTERNS = [
    (re.compile(r"dow_sk_[A-Za-z0-9_\-]{6,}"), "dow_sk_[REDACTED]"),
    (re.compile(r"dow_op_[A-Za-z0-9_\-]{6,}"), "dow_op_[REDACTED]"),
    (re.compile(r"AIza[0-9A-Za-z_\-]{20,}"), "AIza[REDACTED]"),
    (re.compile(r"sk-[A-Za-z0-9_\-]{16,}"), "sk-[REDACTED]"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{8,}"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(postgres(?:ql)?(?:\+\w+)?://[^:/\s]+:)[^@\s]+@"), r"\1[REDACTED]@"),
    (re.compile(r"(?i)(key=)[A-Za-z0-9_\-]{12,}"), r"\1[REDACTED]"),
]


def redact(text: str) -> str:
    for pat, repl in SECRET_PATTERNS:
        text = pat.sub(repl, text)
    return text


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001
            return True
        clean = redact(msg)
        if clean != msg:
            record.msg, record.args = clean, None
        if record.exc_info and not record.exc_text:
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{int(record.msecs):03d}Z",
               "level": record.levelname, "logger": record.name, "msg": record.getMessage()}
        for k in ("request_id", "path", "method", "status", "duration_ms"):
            if hasattr(record, k):
                out[k] = getattr(record, k)
        if record.exc_text:
            out["exc"] = record.exc_text
        elif record.exc_info:
            out["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(out, default=str)


def configure_logging(s: GatewaySettings) -> None:
    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, "_dow", False):
            root.removeHandler(h)
    handler = logging.StreamHandler(sys.stdout)
    handler._dow = True  # type: ignore[attr-defined]
    handler.setFormatter(JsonFormatter() if s.log_format == "json"
                         else logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    handler.addFilter(RedactingFilter())
    root.addHandler(handler)
    root.setLevel(s.log_level)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "httpx"):
        lg = logging.getLogger(name)
        for h in lg.handlers:
            h.addFilter(RedactingFilter())
    logging.getLogger("httpx").setLevel("WARNING")  # httpx logs full URLs at INFO
    logging.getLogger("alembic").setLevel("WARNING")


class _LoginLimiter:
    """Per-client-address sliding window on POST /admin/login (per process). Complements the per-account
    lockout in operators.py, which alone would let one address lock out every account."""

    def __init__(self):
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, who: str, per_min: int) -> int:
        """0 if allowed, else seconds to wait."""
        now = time.monotonic()
        with self._lock:
            q = self._hits[who]
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= per_min:
                return max(1, int(60 - (now - q[0])) + 1)
            q.append(now)
            if len(self._hits) > 10000:  # bound memory under address spraying
                for k in [k for k, v in self._hits.items() if not v][:5000]:
                    del self._hits[k]
            return 0

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


login_limiter = _LoginLimiter()

API_CSP = "default-src 'none'; frame-ancestors 'none'"
GATEWAY_PREFIXES = ("/v1/",)


def client_from_forwarded_for(value: str, hops: int) -> str:
    """Each trusted proxy appends the address it received the request from, so the client is `hops` entries from
    the right. Entries further left were sent by the client itself and can be anything (a spoofed address would
    otherwise give every login attempt a fresh rate-limit bucket)."""
    entries = [e.strip() for e in value.split(",") if e.strip()]
    if not entries:
        return "unknown"
    return entries[-hops] if len(entries) >= hops else entries[0]


class SecurityMiddleware:
    """Pure ASGI middleware (not BaseHTTPMiddleware) so streamed gateway responses and client-disconnect
    detection pass through untouched."""

    def __init__(self, app, settings: GatewaySettings):
        self.app = app
        self.s = settings

    def _client(self, scope) -> str:
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        if self.s.trust_proxy_headers and headers.get("x-forwarded-for"):
            return client_from_forwarded_for(headers["x-forwarded-for"], self.s.trusted_proxy_hops)
        client = scope.get("client")
        return client[0] if client else "unknown"

    def _headers(self, path: str, rid: str, existing: Dict[str, str]) -> list:
        add = {"x-request-id": rid, "x-content-type-options": "nosniff", "x-frame-options": "DENY",
               "referrer-policy": "no-referrer", "cross-origin-opener-policy": "same-origin",
               "permissions-policy": "camera=(), microphone=(), geolocation=()"}
        if not path.startswith(("/docs", "/redoc")):
            add["content-security-policy"] = API_CSP
        if path.startswith(("/admin", "/v1/dow")):
            add["cache-control"] = "no-store"
        if self.s.hsts:
            add["strict-transport-security"] = "max-age=31536000; includeSubDomains"
        return [(k.encode(), v.encode()) for k, v in add.items() if k not in existing]

    async def _send_json(self, send, status: int, body: dict, path: str, rid: str, extra=None):
        data = json.dumps(body).encode()
        headers = [(b"content-type", b"application/json"), (b"content-length", str(len(data)).encode())]
        headers += [(k.encode(), v.encode()) for k, v in (extra or {}).items()]
        headers += self._headers(path, rid, {k.decode(): "" for k, _ in headers})
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": data})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path, method = scope.get("path", ""), scope.get("method", "GET")
        req_headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        rid = req_headers.get("x-request-id") or ""
        if not re.fullmatch(r"[A-Za-z0-9._\-]{1,64}", rid):
            rid = uuid.uuid4().hex[:16]
        # Body size: the gateway routes enforce DOW_MAX_BODY_BYTES while streaming the body; every other route
        # (admin, auth) is small JSON and gets a tighter limit from the declared length here.
        if not path.startswith(GATEWAY_PREFIXES) and method in ("POST", "PUT", "PATCH"):
            cl = req_headers.get("content-length")
            if cl is not None and (not cl.isdigit() or int(cl) > self.s.admin_max_body_bytes):
                return await self._send_json(send, 413, {"detail": "Request body too large"}, path, rid)
            if cl is None and req_headers.get("transfer-encoding"):
                return await self._send_json(send, 411, {"detail": "Content-Length required"}, path, rid)
        if path == "/admin/login" and method == "POST":
            wait = login_limiter.allow(self._client(scope), self.s.login_rate_per_min)
            if wait:
                return await self._send_json(send, 429, {"detail": "Too many login attempts; retry later"}, path, rid,
                                             {"retry-after": str(wait)})
        started = {"v": False, "status": 0}
        t0 = time.perf_counter()

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                started["v"], started["status"] = True, message["status"]
                existing = {k.decode("latin-1").lower(): "" for k, _ in message.get("headers") or []}
                message = {**message, "headers": list(message.get("headers") or []) + self._headers(path, rid, existing)}
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:  # noqa: BLE001  (never leak a stack trace or internal message to the client)
            logger.exception("Unhandled error", extra={"request_id": rid, "path": path, "method": method})
            if not started["v"]:
                await self._send_json(send, 500, {"error": {
                    "message": "Internal error; the request was not completed", "type": "server_error",
                    "code": "internal_error", "request_id": rid}}, path, rid)
            return
        if started["status"] >= 500:
            logger.warning("%s %s -> %s", method, path, started["status"],
                           extra={"request_id": rid, "path": path, "method": method, "status": started["status"],
                                  "duration_ms": int((time.perf_counter() - t0) * 1000)})


def install(app: FastAPI, settings: GatewaySettings) -> None:
    from fastapi.middleware.cors import CORSMiddleware
    if settings.allowed_origins:
        app.add_middleware(CORSMiddleware, allow_origins=list(settings.allowed_origins), allow_credentials=False,
                           allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                           allow_headers=["Authorization", "Content-Type", "X-DoW-Agent", "X-DoW-Run",
                                          "X-DoW-Parent-Run", "X-Request-Id"],
                           expose_headers=["X-DoW-Request-Id", "X-DoW-Decision", "X-DoW-Action", "X-DoW-Approval-Id",
                                           "X-DoW-Reserved-USD", "X-DoW-Actual-USD", "Retry-After", "X-Request-Id"])
    app.add_middleware(SecurityMiddleware, settings=settings)
