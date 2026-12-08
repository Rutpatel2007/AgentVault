"""Shared helpers for reading usage telemetry rows."""
from datetime import datetime, timezone
from typing import Any, Optional

from app.db.supabase import supabase
from app.utils.pricing import event_cost


def parse_ts(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not value:
        return None
    try:
        ts = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def normalize_events(events: list[dict]) -> list[dict]:
    """Returns events with parsed timestamps (`_ts`) and resolved cost (`_cost`),
    sorted oldest first. Rows without a valid timestamp are dropped."""
    out = []
    for e in events or []:
        ts = parse_ts(e.get("timestamp"))
        if ts is None:
            continue
        meta = e.get("metadata") or {}
        out.append({
            **e,
            "_ts": ts,
            "_cost": event_cost(e),
            "_tokens": int(e.get("input_tokens") or 0) + int(e.get("output_tokens") or 0),
            "_tools": int(e.get("tool_calls") or 0),
            "_retry": bool(meta.get("is_retry") or meta.get("retry") or e.get("operation") == "retry" or meta.get("operation") == "retry"),
        })
    out.sort(key=lambda e: e["_ts"])
    return out


def fetch_agent_events(agent_id: str, limit: Optional[int] = 500) -> list[dict]:
    query = (
        supabase
        .table("usage_events")
        .select("*")
        .eq("agent_id", agent_id)
        .order("timestamp", desc=True)
    )
    if limit:
        query = query.limit(limit)
    return query.execute().data or []


def fetch_agent(agent_id: str) -> dict:
    response = supabase.table("agents").select("*").eq("id", agent_id).execute()
    if not response.data:
        raise LookupError(f"Agent '{agent_id}' not found")
    return response.data[0]
