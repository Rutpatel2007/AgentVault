import logging
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import app.core.engine_path  # noqa: F401  (makes the tested Digital Twin engine importable)
from app.db.supabase import supabase

from domain.models import EnterprisePolicy, Task, CurrentExecutionState, ProposedAction
from providers.pricing import ProviderPricingConfig
from providers.usage_event import UsageEvent
from engine.digital_twin import DigitalTwinFacade

logger = logging.getLogger("digital_twin")

# execution_id -> agent_id, so firewall decisions can be attributed to a managed agent.
_SESSION_AGENTS: dict[str, str] = {}


router = APIRouter(
    prefix="/digital-twin",
    tags=["Digital Twin"],
)


class SimulateRequest(BaseModel):
    task: Task
    policy: Optional[EnterprisePolicy] = None


@router.post("/simulate")
def simulate_task(request: SimulateRequest):
    try:
        result = DigitalTwinFacade.simulate_task(
            task=request.task,
            policy=request.policy,
        )
        return result.model_dump()
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        )
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Digital Twin simulation error: {exc}",
        )


class SelectPlanRequest(BaseModel):
    task: Task
    chosen_plan_name: str = "Balanced Plan"
    policy: Optional[EnterprisePolicy] = None


@router.post("/select-plan")
def api_select_plan(req: SelectPlanRequest):
    try:
        return DigitalTwinFacade.select_plan(req.task, req.chosen_plan_name, req.policy)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Plan selection error: {str(e)}")


class ResimulateRequest(BaseModel):
    current_state: CurrentExecutionState
    policy: Optional[EnterprisePolicy] = None


@router.post("/resimulate")
def api_resimulate_execution(req: ResimulateRequest):
    try:
        result = DigitalTwinFacade.resimulate_execution(req.current_state, req.policy)
        return result.model_dump()
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Resimulation error: {str(e)}")


class StartSessionRequest(BaseModel):
    task: Task
    chosen_plan_name: str = "Balanced Plan"
    policy: Optional[EnterprisePolicy] = None
    agent_id: Optional[str] = None


@router.get("/policy/default")
def api_default_policy():
    return EnterprisePolicy().model_dump()


@router.get("/pricing")
def api_pricing():
    return ProviderPricingConfig.as_dict()


def _record_firewall_decision(decision) -> None:
    agent_id = _SESSION_AGENTS.get(decision.execution_id)
    if not agent_id:
        return
    row = {
        "agent_id": agent_id,
        "timestamp": decision.timestamp,
        "action": decision.decision.lower(),
        "reason": "; ".join(decision.reasons) or (
            f"Authorized: projected ${decision.projected_cost:.4f} within plan budget ${decision.allowed_budget:.4f}"
        ),
        "risk_score": round(100 * min(1.0, decision.projected_cost / decision.allowed_budget), 1) if decision.allowed_budget else 100.0,
        "metadata": {
            "source": "runtime_firewall",
            "execution_id": decision.execution_id,
            "action_id": decision.action_id,
            "projected_cost": decision.projected_cost,
            "allowed_budget": decision.allowed_budget,
        },
    }
    try:
        supabase.table("policy_actions").insert(row).execute()
    except Exception as exc:
        logger.warning("Could not record firewall decision: %s", exc)


@router.post("/runtime/start")
def api_start_execution_session(req: StartSessionRequest):
    try:
        session = DigitalTwinFacade.start_execution_session(req.task, req.chosen_plan_name, req.policy)
        if req.agent_id:
            _SESSION_AGENTS[session.execution_id] = req.agent_id
        return {**session.model_dump(), "agent_id": req.agent_id}
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Session initialization error: {str(e)}")


@router.post("/runtime/authorize-action")
def api_authorize_action(action: ProposedAction):
    try:
        decision = DigitalTwinFacade.authorize_action(action.execution_id, action)
        _record_firewall_decision(decision)
        return decision.model_dump()
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Action authorization error: {str(e)}")


@router.post("/runtime/record-event")
def api_record_usage_event(event: UsageEvent):
    try:
        success, msg, act_cost = DigitalTwinFacade.record_usage_event(event)
        if not success:
            raise HTTPException(status_code=400, detail=msg)
        return {"success": success, "message": msg, "actual_cost": act_cost}
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Usage recording error: {str(e)}")


@router.get("/runtime/ledger-state/{execution_id}")
def api_get_ledger_state(execution_id: str):
    session = DigitalTwinFacade.get_session(execution_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"Execution session '{execution_id}' not found")
    try:
        summary = DigitalTwinFacade.get_ledger_state(execution_id)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Ledger retrieval error: {str(e)}")
    return {**summary, "agent_id": _SESSION_AGENTS.get(execution_id)}
