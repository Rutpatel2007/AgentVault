"""HTTP client for the OpenAI-compatible upstream provider."""
from typing import Any, Dict, Optional

import httpx

from app.gateway.config import EXECUTION_MODES, get_settings


class Upstream:
    def __init__(self, base_url: str, api_key: Optional[str], timeout_s: float = 120,
                 transport: Optional[httpx.AsyncBaseTransport] = None, mode: Optional[str] = None):
        """`mode` is the provenance label recorded on each request (live | mock | unverified). An
        injected transport is an in-process stand-in (tests, benchmarks), so it defaults to "mock"."""
        self.base_url = base_url.rstrip("/")
        self.mode = mode or ("mock" if transport is not None else "unverified")
        if self.mode not in EXECUTION_MODES:
            raise ValueError(f"mode must be one of {EXECUTION_MODES}")
        self.api_key = api_key
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_s, connect=10.0), transport=transport,
        )

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def _headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    def build_chat_request(self, body: Dict[str, Any]) -> httpx.Request:
        return self.client.build_request("POST", f"{self.base_url}/chat/completions", json=body,
                                         headers=self._headers())

    async def send(self, req: httpx.Request, stream: bool = False) -> httpx.Response:
        return await self.client.send(req, stream=stream)

    async def aclose(self) -> None:
        await self.client.aclose()


_upstream: Optional[Upstream] = None


def get_upstream() -> Upstream:
    global _upstream
    if _upstream is None:
        s = get_settings()
        _upstream = Upstream(s.upstream_base_url, s.upstream_api_key, s.upstream_timeout_s, mode=s.execution_mode)
    return _upstream


def set_upstream(upstream: Optional[Upstream]) -> None:
    global _upstream
    _upstream = upstream


# ---------------------------------------------------------------- Security Lab mock upstream (Phase 4.7)
class _DropAfter(httpx.AsyncByteStream):
    def __init__(self, data: bytes, n: int):
        self.data, self.n = data, n

    async def __aiter__(self):
        yield self.data[:self.n]
        raise httpx.ReadTimeout("injected: provider connection stalled mid-stream")

    async def aclose(self) -> None:
        pass


class FaultInjectingTransport(httpx.AsyncBaseTransport):
    """Wraps the in-process mock provider. `[mock:drop_after=N]` in the last message makes the response
    stop after N bytes with a read timeout (an interrupted stream). Used only for mock-mode projects."""

    def __init__(self, inner: httpx.AsyncBaseTransport):
        self.inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        import re
        m = re.search(rb"\[mock:drop_after=(\d+)\]", request.content or b"")
        resp = await self.inner.handle_async_request(request)
        if not m:
            return resp
        data = await resp.aread()
        return httpx.Response(resp.status_code, headers=resp.headers, stream=_DropAfter(data, int(m.group(1))))


_lab_upstream: Optional[Upstream] = None


def get_lab_upstream() -> Upstream:
    """The upstream of every project created with provider_mode="mock": the in-process mock provider,
    labelled MOCK_PROVIDER. It has no credentials and no network access."""
    global _lab_upstream
    if _lab_upstream is None:
        from tools.mock_upstream import app as mock_app
        _lab_upstream = Upstream("http://mock-lab/v1", "mock-lab-no-credentials", 60,
                                 transport=FaultInjectingTransport(httpx.ASGITransport(app=mock_app)), mode="mock")
    return _lab_upstream


def upstream_for(project: Dict[str, Any]) -> Upstream:
    return get_lab_upstream() if project.get("provider_mode") == "mock" else get_upstream()
