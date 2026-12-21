"""Prompt registry: versioned prompts with variables and a live pointer.

Promoting a version is one UPDATE, so the live prompt changes without a deploy.
"""
import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth import Team, team_from_auth
from ..db import pool

router = APIRouter()

VAR = re.compile(r"[{][{][ ]*([a-zA-Z0-9_]+)[ ]*[}][}]")


class PromptIn(BaseModel):
    name: str
    description: str = ""


class VersionIn(BaseModel):
    template: str
    variables: list[str] | None = None


class PromoteIn(BaseModel):
    version: int


class RenderIn(BaseModel):
    variables: dict = {}
    version: int | None = None


def _vars(template):
    return sorted(set(VAR.findall(template)))


@router.post("/v1/prompts")
async def create_prompt(data: PromptIn, team: Team = Depends(team_from_auth)):
    row = await pool().fetchrow(
        "insert into prompts (team_id, name, description) values ($1,$2,$3) "
        "on conflict (team_id, name) do update set description = excluded.description "
        "returning id, name, description",
        team.id, data.name, data.description,
    )
    return {"prompt_id": str(row["id"]), "name": row["name"], "description": row["description"]}


@router.post("/v1/prompts/{name}/versions")
async def add_version(name: str, data: VersionIn, team: Team = Depends(team_from_auth)):
    prompt = await pool().fetchrow("select id from prompts where team_id = $1 and name = $2", team.id, name)
    if prompt is None:
        raise HTTPException(status_code=404, detail={"error": "prompt_not_found"})
    version = await pool().fetchval(
        "select coalesce(max(version), 0) + 1 from prompt_versions where prompt_id = $1", prompt["id"])
    row = await pool().fetchrow(
        "insert into prompt_versions (prompt_id, version, template, variables, status) "
        "values ($1,$2,$3,$4,'draft') returning id, version, variables, status",
        prompt["id"], version, data.template, data.variables or _vars(data.template),
    )
    return {"prompt": name, "version": row["version"], "variables": list(row["variables"]), "status": row["status"]}


@router.post("/v1/prompts/{name}/promote")
async def promote(name: str, data: PromoteIn, team: Team = Depends(team_from_auth)):
    prompt = await pool().fetchrow("select id from prompts where team_id = $1 and name = $2", team.id, name)
    if prompt is None:
        raise HTTPException(status_code=404, detail={"error": "prompt_not_found"})
    exists = await pool().fetchval(
        "select 1 from prompt_versions where prompt_id = $1 and version = $2", prompt["id"], data.version)
    if not exists:
        raise HTTPException(status_code=404, detail={"error": "version_not_found"})
    async with pool().acquire() as conn:
        async with conn.transaction():
            await conn.execute("update prompt_versions set status = 'archived' where prompt_id = $1 and status = 'live'", prompt["id"])
            await conn.execute("update prompt_versions set status = 'live' where prompt_id = $1 and version = $2", prompt["id"], data.version)
    return {"prompt": name, "live_version": data.version}


@router.get("/v1/prompts/{name}")
async def get_prompt(name: str, team: Team = Depends(team_from_auth)):
    prompt = await pool().fetchrow("select id, name, description from prompts where team_id = $1 and name = $2", team.id, name)
    if prompt is None:
        raise HTTPException(status_code=404, detail={"error": "prompt_not_found"})
    versions = await pool().fetch(
        "select version, template, variables, status, created_at from prompt_versions where prompt_id = $1 order by version",
        prompt["id"])
    return {
        "name": prompt["name"],
        "description": prompt["description"],
        "live_version": next((v["version"] for v in versions if v["status"] == "live"), None),
        "versions": [{"version": v["version"], "template": v["template"], "variables": list(v["variables"]),
                      "status": v["status"], "created_at": v["created_at"].isoformat()} for v in versions],
    }


@router.post("/v1/prompts/{name}/render")
async def render(name: str, data: RenderIn, team: Team = Depends(team_from_auth)):
    prompt = await pool().fetchrow("select id from prompts where team_id = $1 and name = $2", team.id, name)
    if prompt is None:
        raise HTTPException(status_code=404, detail={"error": "prompt_not_found"})
    if data.version is None:
        row = await pool().fetchrow(
            "select version, template from prompt_versions where prompt_id = $1 and status = 'live'", prompt["id"])
    else:
        row = await pool().fetchrow(
            "select version, template from prompt_versions where prompt_id = $1 and version = $2", prompt["id"], data.version)
    if row is None:
        raise HTTPException(status_code=404, detail={"error": "no_live_version"})

    def sub(match):
        key = match.group(1)
        if key not in data.variables:
            raise HTTPException(status_code=400, detail={"error": "missing_variable", "variable": key})
        return str(data.variables[key])

    return {"version": row["version"], "text": VAR.sub(sub, row["template"])}
