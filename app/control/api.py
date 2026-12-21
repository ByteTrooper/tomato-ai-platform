"""Control plane: teams, keys, policies, prompts, usage."""
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel

from ..auth import Team, new_key, team_from_auth
from ..config import settings
from ..db import pool
from ..gateway import cache
from ..gateway.providers import provider_names

router = APIRouter()


async def admin(x_admin_token: str | None = Header(default=None)):
    if x_admin_token != settings.admin_token:
        raise HTTPException(status_code=401, detail={"error": "admin_token_required"})
    return True


class TeamIn(BaseModel):
    name: str
    rpm: int | None = None
    budget_inr: float | None = None
    monthly_tokens: int | None = None
    blocked_topics: list[str] | None = None
    policy: str | None = None


class TeamPatch(BaseModel):
    rpm: int | None = None
    budget_inr: float | None = None
    monthly_tokens: int | None = None
    blocked_topics: list[str] | None = None
    policy: str | None = None


async def create_team(data: TeamIn):
    row = await pool().fetchrow(
        """
        insert into teams (name, rpm, budget_inr, monthly_tokens, blocked_topics, policy)
        values ($1, coalesce($2::int, $7::int), coalesce($3::numeric, $8::numeric), coalesce($4::int, $9::int), coalesce($5::text[], $10::text[]), coalesce($6::text, 'cheapest'))
        returning id, name, rpm, budget_inr, monthly_tokens, blocked_topics, policy
        """,
        data.name, data.rpm, data.budget_inr, data.monthly_tokens, data.blocked_topics, data.policy,
        settings.default_rpm, settings.default_budget_inr, settings.default_monthly_tokens,
        [t.strip() for t in settings.blocked_topics.split(",") if t.strip()],
    )
    plain, hashed, prefix = new_key()
    await pool().execute(
        "insert into api_keys (team_id, key_hash, key_prefix, label) values ($1,$2,$3,$4)",
        row["id"], hashed, prefix, "default",
    )
    return row, plain


@router.post("/admin/teams")
async def create_team_admin(data: TeamIn, _: bool = Depends(admin)):
    row, plain = await create_team(data)
    return {"team_id": str(row["id"]), "name": row["name"], "api_key": plain,
            "rpm": row["rpm"], "budget_inr": float(row["budget_inr"]), "policy": row["policy"]}


@router.get("/admin/teams")
async def list_teams(_: bool = Depends(admin)):
    rows = await pool().fetch(
        "select id, name, rpm, budget_inr, monthly_tokens, blocked_topics, policy, created_at from teams order by created_at desc"
    )
    return {"teams": [
        {"team_id": str(r["id"]), "name": r["name"], "rpm": r["rpm"], "budget_inr": float(r["budget_inr"]),
         "monthly_tokens": r["monthly_tokens"], "blocked_topics": list(r["blocked_topics"]),
         "policy": r["policy"], "created_at": r["created_at"].isoformat()} for r in rows]}


@router.patch("/admin/teams/{team_id}")
async def patch_team(team_id: str, data: TeamPatch, _: bool = Depends(admin)):
    row = await pool().fetchrow(
        """
        update teams set
          rpm = coalesce($2::int, rpm),
          budget_inr = coalesce($3::numeric, budget_inr),
          monthly_tokens = coalesce($4::int, monthly_tokens),
          blocked_topics = coalesce($5::text[], blocked_topics),
          policy = coalesce($6::text, policy)
        where id = $1
        returning id, name, rpm, budget_inr, monthly_tokens, blocked_topics, policy
        """,
        uuid.UUID(team_id), data.rpm, data.budget_inr, data.monthly_tokens, data.blocked_topics, data.policy,
    )
    if row is None:
        raise HTTPException(status_code=404, detail={"error": "team_not_found"})
    return {"team_id": str(row["id"]), "rpm": row["rpm"], "budget_inr": float(row["budget_inr"]),
            "monthly_tokens": row["monthly_tokens"], "blocked_topics": list(row["blocked_topics"]),
            "policy": row["policy"]}


@router.post("/admin/teams/{team_id}/keys")
async def add_key(team_id: str, _: bool = Depends(admin)):
    exists = await pool().fetchval("select 1 from teams where id = $1", uuid.UUID(team_id))
    if not exists:
        raise HTTPException(status_code=404, detail={"error": "team_not_found"})
    plain, hashed, prefix = new_key()
    await pool().execute("insert into api_keys (team_id, key_hash, key_prefix) values ($1,$2,$3)",
                         uuid.UUID(team_id), hashed, prefix)
    return {"api_key": plain, "prefix": prefix}


@router.get("/v1/models")
async def models():
    data = [{"id": name, "object": "model", "owned_by": "tomato-gateway"} for name in provider_names()]
    data.append({"id": "auto", "object": "model", "owned_by": "tomato-gateway"})
    return {"object": "list", "data": data}


@router.get("/v1/usage")
async def usage(team: Team = Depends(team_from_auth)):
    row = await pool().fetchrow(
        """
        select coalesce(sum(prompt_tokens),0) as pt, coalesce(sum(completion_tokens),0) as ct,
               coalesce(sum(cost_inr),0) as inr, count(*) as requests
        from spend_ledger where team_id = $1 and created_at >= date_trunc('month', now())
        """,
        team.id,
    )
    return {"team_id": str(team.id), "month": "current",
            "prompt_tokens": int(row["pt"]), "completion_tokens": int(row["ct"]),
            "total_tokens": int(row["pt"]) + int(row["ct"]),
            "spend_inr": round(float(row["inr"]), 4), "budget_inr": team.budget_inr,
            "requests": int(row["requests"]), "cache": await cache.hit_rate(team.id)}
