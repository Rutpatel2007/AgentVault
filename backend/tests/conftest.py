import os
import sys
from pathlib import Path

import pytest

# Tests are hermetic: a developer's .env (e.g. the one docker compose uses) is never read.
os.environ["DOW_DOTENV"] = "0"
# Force the in-memory store for tests, even if a .env with Supabase credentials exists.
os.environ["SUPABASE_URL"] = ""
os.environ["SUPABASE_PUBLISHABLE_KEY"] = ""
os.environ["GEMINI_API_KEY"] = ""
os.environ["DOW_UPSTREAM_API_KEY"] = ""
# Extra providers (DOW_PROVIDERS) are off unless a test turns them on.
os.environ["DOW_PROVIDERS"] = ""
# The legacy hackathon API is off by default (Stage B); its own tests need it mounted.
os.environ["DOW_ENABLE_LEGACY_API"] = "1"
os.environ.setdefault("DOW_ENV", "test")
# Many tests log in from the same test-client address; the per-address login limit has its own test.
os.environ.setdefault("DOW_LOGIN_RATE_PER_MIN", "100000")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


# No paid or external calls, ever: the suite may only open loopback and Unix sockets (the in-process mock provider,
# the uvicorn-served mock, local Postgres). Anything else fails the test that tried it.
def _install_network_guard():
    import ipaddress
    import socket

    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex

    def _check(sock, address):
        if sock.family == getattr(socket, "AF_UNIX", None):
            return
        host = address[0] if isinstance(address, tuple) else address
        try:
            if ipaddress.ip_address(host).is_loopback:
                return
        except ValueError:
            if host == "localhost":
                return
        raise RuntimeError(f"Tests must not reach the network (attempted connection to {host!r})")

    def connect(sock, address):
        _check(sock, address)
        return real_connect(sock, address)

    def connect_ex(sock, address):
        _check(sock, address)
        return real_connect_ex(sock, address)

    socket.socket.connect, socket.socket.connect_ex = connect, connect_ex


_install_network_guard()


@pytest.fixture(autouse=True)
def clean_store():
    from app.db.supabase import supabase, InMemoryClient
    assert isinstance(supabase, InMemoryClient)
    supabase.reset()
    yield
    supabase.reset()


@pytest.fixture
def client():
    from fastapi.testclient import TestClient
    from app.main import app
    return TestClient(app)
