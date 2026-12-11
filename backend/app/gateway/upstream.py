"""HTTP client for the OpenAI-compatible upstream provider."""
from typing import Any, Dict, Optional

import httpx

from app.gateway.config import EXECUTION_MODES, get_settings


class Upstream:
    def __init__(self, base_url: str, api_key: Optional[str], timeout_s: float = 120,
                 transport: Optional[httpx.AsyncBaseTransport] = None, mode: Optional[str] = None,
                 provider: Optional[str] = None, output_cap_param: Optional[str] = None):
        """`mode` is the provenance label recorded on each request (live | mock | unverified). An
        injected transport is an in-process stand-in (tests, benchmarks), so it defaults to "mock"."""
        self.base_url = base_url.rstrip("/")
        self.mode = mode or ("mock" if transport is not None else "unverified")
        if self.mode not in EXECUTION_MODES:
            raise ValueError(f"mode must be one of {EXECUTION_MODES}")
        self.api_key = api_key
        self.provider = provider  # preset id (providers.py), None for the single default upstream
        self.output_cap_param = output_cap_param  # e.g. "max_completion_tokens" for OpenAI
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


_provider_upstreams: Dict[str, Upstream] = {}


def get_provider_upstream(pid: str) -> Upstream:
    """The upstream client of one enabled provider preset (DOW_PROVIDERS), created on first use."""
    up = _provider_upstreams.get(pid)
    if up is None:
        from app.gateway import providers
        from app.gateway.config import execution_mode_for
        p = providers.PRESETS[pid]
        base = providers.base_url_for(p)
        mode = execution_mode_for(base) if p.billing else "unverified"
        up = Upstream(base, providers.key_for(p), get_settings().upstream_timeout_s, mode=mode, provider=pid,
                      output_cap_param=p.output_cap_param)
        _provider_upstreams[pid] = up
    return up


def set_provider_upstream(pid: str, upstream: Optional[Upstream]) -> None:
    """Replaces (or with None, forgets) one provider's upstream client (tests)."""
    if upstream is None:
        _provider_upstreams.pop(pid, None)
    else:
        _provider_upstreams[pid] = upstream


async def aclose_all() -> None:
    for up in [get_upstream(), *_provider_upstreams.values()]:
        await up.aclose()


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


def upstream_for(project: Dict[str, Any], model: Optional[str] = None) -> Upstream:
    """Mock-mode projects always get the in-process mock provider. Otherwise the provider that serves the model
    (DOW_PROVIDERS), or the single default upstream."""
    if project.get("provider_mode") == "mock":
        return get_lab_upstream()
    from app.gateway import providers
    pid = providers.routed_provider(model) if isinstance(model, str) else None
    return get_provider_upstream(pid) if pid else get_upstream()
