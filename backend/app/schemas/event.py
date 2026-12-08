from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class UsageEventCreate(BaseModel):
    agent_id: str
    timestamp: datetime | None = None

    model: str = Field(min_length=1, max_length=100)

    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)

    tool_calls: int = Field(ge=0)
    latency_ms: int = Field(ge=0)

    # Optional provider details. Tool usage is priced per unit (e.g. searches).
    provider: str | None = None
    operation: str | None = None
    units: int = Field(default=0, ge=0)
    # Billed cost reported by the provider, if known. Takes precedence over the estimate.
    actual_cost: float | None = Field(default=None, ge=0)
    is_retry: bool = False

    metadata: dict[str, Any] | None = None
