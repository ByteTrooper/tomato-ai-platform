"""Shadow traffic: send a copy of a request to a candidate model, then compare.

Rules that keep this honest:
  * the caller's answer is never changed and never waits for the copy: the shadow
    call runs in a background task after the primary response is ready;
  * the comparison is a deterministic text similarity, not a model judging a model,
    for the same reason the eval auditor refuses numbers it cannot trace;
  * a failed shadow call records its failure and changes nothing for the caller.
"""
import asyncio
import difflib
import logging
import time

import httpx
from fastapi import APIRouter, Depends, Query

from ..auth import Team, team_from_auth
from ..db import pool
from .http import borrowed
from .providers import by_model_name

log = logging.getLogger("tomato.shadow")
router = APIRouter()


def similarity(primary_text, shadow_text):
    """0 to 1. A deterministic string ratio, so the number can be reproduced."""
    return round(difflib.SequenceMatcher(None, primary_text or "", shadow_text or "").ratio(), 3)


def schedule(*, team, request_id, messages, shadow_model, primary_provider, primary_model,
             primary_text, primary_ms, max_tokens=None):
    asyncio.create_task(_run(team=team, request_id=request_id, messages=messages,
                             shadow_model=shadow_model, primary_provider=primary_provider,
                             primary_model=primary_model, primary_text=primary_text,
                             primary_ms=primary_ms, max_tokens=max_tokens))


async def _run(*, team, request_id, messages, shadow_model, primary_provider, primary_model,
               primary_text, primary_ms, max_tokens=None):
    provider = by_model_name(shadow_model)
    if provider is None:
        return
    payload = {"model": provider.model, "messages": messages}
    if max_tokens:
        payload["max_tokens"] = max_tokens
    started = time.perf_counter()
    status, text, error = "ok", "", None
    try:
        async with borrowed() as client:
            r = await client.post(
                provider.chat_url,
                headers={"Authorization": "Bearer " + provider.api_key, "Content-Type": "application/json"},
                json=payload,
            )
        if r.status_code >= 400:
            status, error = "failed", "upstream %s: %s" % (r.status_code, r.text[:200])
        else:
            data = r.json()
            text = (((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or ""
    except httpx.HTTPError as exc:
        status, error = "failed", str(exc)[:200]
    shadow_ms = int((time.perf_counter() - started) * 1000)
    score = similarity(primary_text, text) if status == "ok" else None
    try:
        await pool().execute(
            """
            insert into shadow_results
              (request_id, team_id, primary_provider, primary_model, primary_text, primary_ms,
               shadow_provider, shadow_model, shadow_text, shadow_ms, similarity, status, error)
            values ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)
            """,
            request_id, team.id, primary_provider, primary_model, (primary_text or "")[:4000],
            primary_ms, provider.name, provider.model, (text or "")[:4000], shadow_ms,
            score, status, error,
        )
    except Exception:  # never let the shadow path break anything
        log.exception("shadow write failed for %s", request_id)


@router.get("/v1/shadow/report")
async def shadow_report(team: Team = Depends(team_from_auth), limit: int = Query(default=20, le=100)):
    rows = await pool().fetch(
        """
        select request_id, primary_provider, primary_model, primary_ms, shadow_provider, shadow_model,
               shadow_ms, similarity, status, error, created_at,
               left(primary_text, 240) as primary_excerpt, left(shadow_text, 240) as shadow_excerpt
        from shadow_results where team_id = $1 order by created_at desc limit $2
        """,
        team.id, limit,
    )
    agg = await pool().fetchrow(
        """
        select count(*) as comparisons,
               coalesce(avg(similarity), 0) as mean_similarity,
               count(*) filter (where similarity >= 0.8) as close_matches,
               count(*) filter (where status <> 'ok') as failures
        from shadow_results where team_id = $1
        """,
        team.id,
    )
    comparisons = int(agg["comparisons"])
    return {
        "comparisons": comparisons,
        "mean_similarity": round(float(agg["mean_similarity"]), 3) if comparisons else None,
        "close_matches": int(agg["close_matches"]),
        "failures": int(agg["failures"]),
        "recent": [
            {"request_id": r["request_id"],
             "primary": {"provider": r["primary_provider"], "model": r["primary_model"], "ms": r["primary_ms"],
                         "excerpt": r["primary_excerpt"]},
             "shadow": {"provider": r["shadow_provider"], "model": r["shadow_model"], "ms": r["shadow_ms"],
                        "excerpt": r["shadow_excerpt"]},
             "similarity": None if r["similarity"] is None else float(r["similarity"]),
             "status": r["status"], "error": r["error"], "created_at": r["created_at"].isoformat()}
            for r in rows
        ],
    }
