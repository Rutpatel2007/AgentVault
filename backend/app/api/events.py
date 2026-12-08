from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException

from app.db.supabase import supabase
from app.schemas.event import UsageEventCreate
from app.utils.pricing import calculate_event_cost, is_known_model


router = APIRouter(
    prefix="/events",
    tags=["Telemetry"],
)


def build_event_row(event: UsageEventCreate) -> dict:
    timestamp = event.timestamp or datetime.now(timezone.utc)

    estimated_cost = calculate_event_cost(
        model=event.model,
        input_tokens=event.input_tokens,
        output_tokens=event.output_tokens,
        provider=event.provider,
        operation=event.operation,
        units=event.units,
    )

    # provider/operation/actual cost live in metadata so the row fits the existing
    # usage_events table without a schema migration.
    metadata = dict(event.metadata or {})
    metadata.update({
        "provider": event.provider or ("gemini" if is_known_model(event.model) else None),
        "operation": event.operation or ("generate_content" if event.input_tokens or event.output_tokens else None),
        "units": event.units,
        "is_retry": event.is_retry or bool(metadata.get("is_retry")),
        "priced_model_known": is_known_model(event.model),
    })
    if event.actual_cost is not None:
        metadata["actual_cost"] = event.actual_cost

    return {
        "agent_id": event.agent_id,
        "timestamp": timestamp.isoformat(),
        "model": event.model,
        "input_tokens": event.input_tokens,
        "output_tokens": event.output_tokens,
        "tool_calls": event.tool_calls,
        "latency_ms": event.latency_ms,
        "estimated_cost": estimated_cost,
        "metadata": metadata,
    }


@router.post("/")
def create_usage_event(event: UsageEventCreate):
    response = (
        supabase
        .table("usage_events")
        .insert(build_event_row(event))
        .execute()
    )

    if not response.data:
        raise HTTPException(
            status_code=500,
            detail="Failed to create usage event",
        )

    return response.data[0]
