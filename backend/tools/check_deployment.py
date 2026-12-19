"""Checks a deployed gateway from the outside, the way a visitor reaches it: HTTPS, health, security headers, what must
stay private, and that the console and the Security Lab are served. Read-only: it signs nobody in, creates nothing and
makes no provider call (the one login attempt uses a random user name that does not exist).

    python backend/tools/check_deployment.py https://agentvault.onrender.com

Standard library only, so it runs on any machine with Python 3.9+. The first request may take a minute when the host
has put an idle free instance to sleep. Exit code 0 when every check passes."""
import json
import secrets
import ssl
import sys
import time
import urllib.error
import urllib.request
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # report redirects instead of following them
        return None


_opener = urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=ssl.create_default_context()))


def fetch(url: str, method: str = "GET", body: Optional[dict] = None,
          timeout: float = 90) -> Tuple[int, Dict[str, str], bytes]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json", "User-Agent": "agentvault-check/1"})
    try:
        with _opener.open(req, timeout=timeout) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()


def main(argv: List[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    base = argv[1].rstrip("/")
    u = urlparse(base)
    results: List[Tuple[bool, str]] = []

    def check(ok: bool, name: str, detail: str = "") -> None:
        results.append((ok, name))
        print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f": {detail}" if detail and not ok else ""))

    if u.scheme != "https" or not u.hostname:
        print("Give the public https:// address of the deployment.")
        return 2

    # 1. Wake the instance (free hosts sleep when idle) and check readiness.
    print(f"Checking {base} (the first request can take up to a minute if the instance was asleep)...")
    started = time.time()
    status, ready_body = 0, b""
    while time.time() - started < 180:
        try:
            status, _, ready_body = fetch(base + "/health/ready")
            if status == 200:
                break
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            if isinstance(getattr(exc, "reason", None), ssl.SSLError):
                check(False, "TLS certificate is valid", str(exc))
                return 1
        time.sleep(5)
    check(status == 200, "/health/ready answers 200", f"got {status} {ready_body[:300]!r}")
    try:
        ready = json.loads(ready_body or b"{}")
    except ValueError:
        ready = {}
    checks = ready.get("checks", {})
    check(checks.get("database") == "ok", "database reachable", str(checks))
    check(checks.get("schema") == "ok", "schema at the latest migration", str(checks))
    check(ready.get("environment") == "production", "running with DOW_ENV=production", str(ready.get("environment")))
    print(f"       provider: {checks.get('provider', '?')}")
    check(True, "TLS certificate is valid")  # any https request above would have failed otherwise

    # 2. Plain http is redirected to https.
    try:
        s, h, _ = fetch(f"http://{u.netloc}/health", timeout=30)
        check(s in (301, 302, 307, 308) and h.get("location", "").startswith("https://"),
              "http:// redirects to https://", f"got {s} {h.get('location')}")
    except (urllib.error.URLError, OSError) as exc:  # port 80 closed is fine too
        check(True, f"http:// not served ({type(exc).__name__})")

    # 3. The console and the Security Lab, with their security headers.
    s, h, body = fetch(base + "/dashboard")
    check(s == 200 and b"<html" in body.lower(), "console served at /dashboard", f"got {s}")
    check("strict-transport-security" in h, "HSTS header present")
    check("script-src 'self'" in h.get("content-security-policy", ""), "console has a strict Content-Security-Policy",
          h.get("content-security-policy", "missing"))
    check(h.get("x-frame-options") == "DENY", "framing denied (X-Frame-Options)")
    s, _, _ = fetch(base + "/lab")
    check(s == 200, "Security Lab served at /lab", f"got {s}")

    # 4. What must not be public.
    for path in ("/docs", "/openapi.json"):
        s, _, _ = fetch(base + path)
        check(s == 404, f"{path} disabled in production", f"got {s}")
    s, _, _ = fetch(base + "/metrics")
    check(s in (401, 404), "/metrics not public", f"got {s}")
    s, _, body = fetch(base + "/v1/chat/completions", "POST",
                       {"model": "gemini-3.5-flash-lite", "messages": [{"role": "user", "content": "hi"}]})
    check(s == 401, "gateway refuses a request without an API key", f"got {s} {body[:200]!r}")
    s, _, body = fetch(base + "/admin/login", "POST",
                       {"username": "check-" + secrets.token_hex(6), "password": secrets.token_urlsafe(16)})
    check(s in (401, 429), "login refuses an unknown user (no server error)", f"got {s} {body[:200]!r}")
    s, _, body = fetch(base + "/admin/projects")
    check(s == 401, "admin API needs a session", f"got {s}")

    failed = [n for ok, n in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
