"""Eval runner: compare prompt versions across models, in the background.

A run is queued in the database and executed by an asyncio task, so the request that
starts it returns immediately. Every model call goes back through the gateway with an
internal team key, so evals are budgeted, cached and traced like any other traffic.
"""
import asyncio
import json
import os
import statistics
import time
import uuid

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth import Team, team_from_auth
from ..config import settings
from ..db import pool
from .audit import record_metric

router = APIRouter()

INTERNAL_KEY = None


def _base_url():
    return os.getenv("INTERNAL_BASE_URL", "http://127.0.0.1:" + os.getenv("PORT", "8000"))


async def ensure_internal_key():
    """One team that the eval runner and the reference agent call through."""
    global INTERNAL_KEY
    if INTERNAL_KEY:
        return INTERNAL_KEY
    row = await pool().fetchrow("select id from teams where name = 'internal-evals'")
    if row is None:
        row = await pool().fetchrow(
            "insert into teams (name, rpm, budget_inr, monthly_tokens, policy) "
            "values ('internal-evals', 600, 1000, 50000000, 'cheapest') returning id")
    from ..auth import new_key
    plain, hashed, prefix = new_key()
    await pool().execute("insert into api_keys (team_id, key_hash, key_prefix, label) values ($1,$2,$3,'eval')",
                         row["id"], hashed, prefix)
    INTERNAL_KEY = plain
    return plain


class DatasetIn(BaseModel):
    name: str


class CaseIn(BaseModel):
    input: str
    expected: str = ""


class RunIn(BaseModel):
    dataset_id: str
    prompt_name: str
    versions: list[int]
    models: list[str]
    metric: str = "contains"


@router.post("/v1/evals/datasets")
async def create_dataset(data: DatasetIn):
    row = await pool().fetchrow(
        "insert into eval_datasets (name) values ($1) on conflict (name) do update set name = excluded.name "
        "returning id, name", data.name)
    return {"dataset_id": str(row["id"]), "name": row["name"]}


@router.post("/v1/evals/datasets/{dataset_id}/cases")
async def add_cases(dataset_id: str, cases: list[CaseIn]):
    async with pool().acquire() as conn:
        await conn.executemany(
            "insert into eval_cases (dataset_id, input, expected) values ($1,$2,$3)",
            [(uuid.UUID(dataset_id), c.input, c.expected) for c in cases])
    total = await pool().fetchval("select count(*) from eval_cases where dataset_id = $1", uuid.UUID(dataset_id))
    return {"dataset_id": dataset_id, "cases": int(total)}


@router.post("/v1/evals/runs")
async def start_run(data: RunIn):
    dataset = await pool().fetchrow("select id, name from eval_datasets where id = $1", uuid.UUID(data.dataset_id))
    if dataset is None:
        raise HTTPException(status_code=404, detail={"error": "dataset_not_found"})
    run = await pool().fetchrow(
        "insert into eval_runs (dataset_id, models, status) values ($1,$2,'queued') returning id",
        dataset["id"], data.models)
    asyncio.create_task(_execute(run["id"], data))
    return {"run_id": str(run["id"]), "status": "queued", "dataset": dataset["name"],
            "versions": data.versions, "models": data.models}


@router.get("/v1/evals/runs")
async def list_runs():
    rows = await pool().fetch(
        "select id, dataset_id, status, models, summary, created_at, finished_at from eval_runs order by created_at desc limit 20")
    return {"runs": [{"run_id": str(r["id"]), "dataset_id": str(r["dataset_id"]), "status": r["status"],
                      "models": list(r["models"]), "summary": r["summary"],
                      "created_at": r["created_at"].isoformat()} for r in rows]}


@router.get("/v1/evals/runs/{run_id}")
async def get_run(run_id: str):
    run = await pool().fetchrow("select * from eval_runs where id = $1", uuid.UUID(run_id))
    if run is None:
        raise HTTPException(status_code=404, detail={"error": "run_not_found"})
    rows = await pool().fetch(
        "select variant, model, score, latency_ms, cost_inr, output from eval_results where run_id = $1 order by variant, model",
        run["id"])
    return {"run_id": str(run["id"]), "status": run["status"], "summary": run["summary"],
            "error": run["error"], "results": [{"variant": r["variant"], "model": r["model"],
            "score": float(r["score"]) if r["score"] is not None else None,
            "latency_ms": r["latency_ms"], "cost_inr": float(r["cost_inr"] or 0),
            "output": (r["output"] or "")[:300]} for r in rows]}


def _score(metric, expected, output):
    if metric == "exact":
        return 1.0 if output.strip().lower() == expected.strip().lower() else 0.0
    return 1.0 if expected.strip().lower() in output.strip().lower() else 0.0


async def _render(prompt_name, version, variables):
    row = await pool().fetchrow(
        "select pv.template from prompt_versions pv join prompts p on p.id = pv.prompt_id "
        "where p.name = $1 and pv.version = $2", prompt_name, version)
    if row is None:
        return None
    text = row["template"]
    for key, value in variables.items():
        text = text.replace("{{" + key + "}}", str(value))
    return text


async def _execute(run_id, data):
    key = await ensure_internal_key()
    try:
        cases = await pool().fetch(
            "select id, input, expected from eval_cases where dataset_id = $1", uuid.UUID(data.dataset_id))
        if not cases:
            await pool().execute("update eval_runs set status = 'failed', error = 'no cases', finished_at = now() where id = $1", run_id)
            return
        await pool().execute("update eval_runs set status = 'running' where id = $1", run_id)
        summary = {}
        async with httpx.AsyncClient(timeout=120) as client:
            for version in data.versions:
                for model in data.models:
                    variant = "v" + str(version)
                    scores, latencies, costs = [], [], []
                    for case in cases:
                        text = await _render(data.prompt_name, version, {"input": case["input"], "question": case["input"]})
                        if text is None:
                            continue
                        body = {"model": model, "messages": [{"role": "user", "content": text}], "temperature": 0}
                        t0 = time.perf_counter()
                        try:
                            r = await client.post(_base_url() + "/v1/chat/completions",
                                                  headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                                                  json=body)
                            payload = r.json()
                            output = ((payload.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                            cost = float((payload.get("x_tomato") or {}).get("cost_inr") or 0)
                        except Exception as exc:
                            output, cost = "ERROR " + str(exc)[:100], 0.0
                        latency = int((time.perf_counter() - t0) * 1000)
                        score = _score(data.metric, case["expected"], output)
                        scores.append(score); latencies.append(latency); costs.append(cost)
                        await pool().execute(
                            "insert into eval_results (run_id, variant, model, case_id, output, score, latency_ms, cost_inr) "
                            "values ($1,$2,$3,$4,$5,$6,$7,$8)",
                            run_id, variant, model, case["id"], output[:2000], score, latency, cost)
                    summary[variant + "/" + model] = {
                        "accuracy": round(statistics.mean(scores), 4) if scores else 0.0,
                        "p50_latency_ms": int(statistics.median(latencies)) if latencies else 0,
                        "total_cost_inr": round(sum(costs), 4),
                        "cases": len(scores),
                    }
                    for _metric, _value in summary[variant + "/" + model].items():
                        await record_metric(run_id, variant, model, _metric, _value)
        await pool().execute(
            "update eval_runs set status = 'finished', summary = $2::jsonb, finished_at = now() where id = $1",
            run_id, json.dumps(summary))
    except Exception as exc:
        await pool().execute("update eval_runs set status = 'failed', error = $2, finished_at = now() where id = $1",
                             run_id, str(exc)[:300])
