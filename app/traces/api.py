"""Read side of tracing: per-request traces and the dashboard aggregates."""
import json
from fastapi import APIRouter, Depends, Query

from ..auth import Team, team_from_auth
from ..db import pool
from . import pipeline

router = APIRouter()


@router.get("/v1/traces")
async def list_traces(team: Team = Depends(team_from_auth), limit: int = Query(default=50, le=500)):
    rows = await pool().fetch(
        """
        select request_id, provider, model, route_policy, attempts, fallback_used, cache_hit,
               status, http_status, latency_ms, upstream_ms, prompt_tokens, completion_tokens,
               cost_inr, guardrails, error, timings, created_at
        from traces where team_id = $1 order by created_at desc limit $2
        """,
        team.id, limit,
    )
    return {"traces": [
        {"request_id": r["request_id"], "provider": r["provider"], "model": r["model"],
         "route_policy": r["route_policy"], "attempts": r["attempts"], "fallback_used": r["fallback_used"],
         "cache_hit": r["cache_hit"], "status": r["status"], "http_status": r["http_status"],
         "latency_ms": r["latency_ms"], "upstream_ms": r["upstream_ms"],
         "prompt_tokens": r["prompt_tokens"], "completion_tokens": r["completion_tokens"],
         "cost_inr": float(r["cost_inr"] or 0),
         "guardrails": json.loads(r["guardrails"]) if isinstance(r["guardrails"], str) else r["guardrails"],
         "error": r["error"],
         "timings": json.loads(r["timings"]) if isinstance(r["timings"], str) else (r["timings"] or {}),
         "created_at": r["created_at"].isoformat()} for r in rows]}


@router.get("/v1/dashboard")
async def dashboard(team: Team = Depends(team_from_auth)):
    row = await pool().fetchrow(
        """
        select count(*) as requests,
               coalesce(percentile_cont(0.5) within group (order by latency_ms), 0) as p50,
               coalesce(percentile_cont(0.95) within group (order by latency_ms), 0) as p95,
               count(*) filter (where status in ('failed', 'rejected')) as errors,
               coalesce(sum(cost_inr), 0) as spend,
               count(*) filter (where cache_hit) as cache_hits,
               count(*) filter (where fallback_used) as fallbacks
        from traces where team_id = $1 and created_at >= now() - interval '24 hours'
        """,
        team.id,
    )
    requests = int(row["requests"])
    by_provider = await pool().fetch(
        """
        select provider, count(*) as n, coalesce(sum(cost_inr),0) as spend,
               coalesce(percentile_cont(0.95) within group (order by latency_ms), 0) as p95
        from traces where team_id = $1 and created_at >= now() - interval '24 hours'
        group by provider order by n desc
        """,
        team.id,
    )
    return {
        "window": "24h",
        "requests": requests,
        "p50_latency_ms": round(float(row["p50"]), 1),
        "p95_latency_ms": round(float(row["p95"]), 1),
        "error_rate": round(int(row["errors"]) / requests, 4) if requests else 0.0,
        "spend_inr": round(float(row["spend"]), 4),
        "cache_hit_rate": round(int(row["cache_hits"]) / requests, 4) if requests else 0.0,
        "fallbacks": int(row["fallbacks"]),
        "by_provider": [{"provider": r["provider"], "requests": r["n"],
                         "spend_inr": round(float(r["spend"]), 4),
                         "p95_latency_ms": round(float(r["p95"]), 1)} for r in by_provider],
        "trace_pipeline": pipeline.stats(),
    }
