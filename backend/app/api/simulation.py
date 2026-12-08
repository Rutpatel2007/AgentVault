from fastapi import APIRouter, HTTPException, Query

from app.services.attack_simulator import SCENARIOS, run_scenario

router = APIRouter(
    prefix="/agents",
    tags=["Simulation"],
)


@router.get("/simulation/scenarios")
def list_scenarios():
    return {"scenarios": SCENARIOS}


@router.post("/{agent_id}/simulate")
def simulate_agent(agent_id: str, scenario: str = Query("request_flood")):
    try:
        return run_scenario(agent_id, scenario)

    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=str(exc),
        )
