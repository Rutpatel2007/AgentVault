from fastapi import APIRouter, HTTPException

from app.services.attack_detection import attack_history, scan_agent


router = APIRouter(
    prefix="/agents",
    tags=["Attacks"],
)


@router.get("/{agent_id}/attacks")
def get_agent_attacks(agent_id: str):
    """Live detection (not persisted) plus previously recorded attack events."""
    try:
        current = scan_agent(agent_id, persist=False)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {
        "agent_id": agent_id,
        "current": current,
        "history": attack_history(agent_id),
    }


@router.post("/{agent_id}/attacks/scan")
def scan_agent_attacks(agent_id: str):
    """Runs all detectors and records any detected attacks in attack_events."""
    try:
        return scan_agent(agent_id, persist=True)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
