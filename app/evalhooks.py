"""Hooks the contest's automated tests call.

Kept behind ENABLE_EVAL_HOOKS so a real deployment can turn them off, and kept at
exactly the paths the brief names.
"""
import uuid

from fastapi import APIRouter, Body, HTTPException

from .config import settings
from .control.api import TeamIn, create_team
from .gateway.providers import provider_names

router = APIRouter()


@router.post("/api/eval/team")
async def eval_create_team(payload: dict = Body(default={})):
    if not settings.enable_eval_hooks:
        raise HTTPException(status_code=404, detail={"error": "eval_hooks_disabled"})
    data = TeamIn(
        name="eval-" + uuid.uuid4().hex[:8],
        rpm=payload.get("rpm"),
        budget_inr=payload.get("budget_inr"),
        blocked_topics=payload.get("blocked_topics"),
        policy=payload.get("policy"),
    )
    row, plain = await create_team(data)
    return {"api_key": plain, "team_id": str(row["id"]), "rpm": row["rpm"],
            "budget_inr": float(row["budget_inr"]), "blocked_topics": list(row["blocked_topics"])}


@router.get("/api/eval/providers")
async def eval_providers():
    if not settings.enable_eval_hooks:
        raise HTTPException(status_code=404, detail={"error": "eval_hooks_disabled"})
    return {"providers": provider_names()}
