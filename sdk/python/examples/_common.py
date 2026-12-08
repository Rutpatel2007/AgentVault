"""Shared setup for the examples: reads DOW_BASE_URL and DOW_API_KEY from the environment (never hard-code keys).

Every example talks to a real, running gateway through the SDK. Whether the answers come from Gemini or from the
gateway's built-in mock provider is decided by the PROJECT (provider_mode), never by the example: `provenance()`
asks the gateway and every example prints it, so mock output is always labelled MOCK_PROVIDER.
Start a gateway and a mock project in one command: see docs/quickstart.md."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dow_sdk import DoW  # noqa: E402

MODEL = os.getenv("DOW_EXAMPLE_MODEL") or os.getenv("GEMINI_MODEL") or "gemini-2.5-flash-lite"


def client_from_env() -> DoW:
    key = os.getenv("DOW_API_KEY")
    if not key:
        sys.exit("Set DOW_API_KEY to a dow_sk_ project key (python -m app.gateway.cli create-project --mock --with-key)")
    return DoW(os.getenv("DOW_BASE_URL", "http://localhost:8000"), key)


def provenance(dow: DoW) -> str:
    """MOCK_PROVIDER if the key's project is a mock-mode project, else LIVE_PROVIDER (a real, billed provider)."""
    return "MOCK_PROVIDER" if dow.budget().get("provider_mode") == "mock" else "LIVE_PROVIDER"


def mock(dow: DoW, marker: str) -> str:
    """A mock-provider control marker (e.g. "[mock:tokens=200]") on mock projects; nothing on a real provider."""
    return f" {marker}" if provenance(dow) == "MOCK_PROVIDER" else ""
