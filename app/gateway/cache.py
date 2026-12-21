"""Semantic cache.

An entry is reused only when the team, the prompt shape, the requested model and a
cosine similarity above the configured threshold all match. The threshold is the
safety dial, so hits are logged with their similarity score.
"""
import hashlib
import json

import httpx

from ..config import settings
from ..db import pool
from .http import borrowed
from .resilience import breaker


def prompt_key(model, temperature, system_text, tools):
    raw = json.dumps(
        {"model": model, "t": round(float(temperature), 3), "s": system_text, "tools": tools},
        sort_keys=True,
    )
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


async def embed(text):
    if not settings.gemini_api_key:
        return None
    # The embedding provider sits on the hot path. Once it has failed a few times
    # the breaker opens and the cache is skipped entirely for a while, which is
    # cheaper than paying for a round trip that is going to fail. The request still
    # goes to the provider either way: the cache only ever saves work.
    cb = breaker("embedding")
    if not cb.allow():
        return None
    payload = {"model": settings.embed_model, "input": text[:6000]}
    if settings.embed_dims:
        payload["dimensions"] = settings.embed_dims
    try:
        async with borrowed() as client:
            r = await client.post(
                settings.gemini_base_url.rstrip("/") + "/embeddings",
                headers={"Authorization": "Bearer " + settings.gemini_api_key},
                json=payload,
                timeout=8.0,
            )
    except httpx.HTTPError:
        # The cache is an optimisation. If the embedding call fails or is rate
        # limited the request still goes to the provider: a slow or broken cache
        # must never be the reason a completion fails.
        cb.record_failure()
        return None
    if r.status_code >= 400:
        cb.record_failure()
        return None
    cb.record_success()
    data = r.json()
    try:
        vec = data["data"][0]["embedding"]
    except (KeyError, IndexError):
        return None
    if len(vec) != settings.embed_dims:
        return None
    return vec


def _vec_literal(vec):
    return "[" + ",".join("%.6f" % v for v in vec) + "]"


async def lookup(team_id, key, text):
    if not settings.cache_enabled:
        return None
    vec = await embed(text)
    if vec is None:
        return None
    row = await pool().fetchrow(
        """
        select response, provider, model, 1 - (embedding <=> $3::vector) as similarity
        from cache_entries
        where team_id = $1 and prompt_key = $2 and expires_at > now()
          and 1 - (embedding <=> $3::vector) >= $4
        order by embedding <=> $3::vector
        limit 1
        """,
        team_id, key, _vec_literal(vec), settings.cache_threshold,
    )
    if row is None:
        return None
    resp = row["response"]
    if isinstance(resp, str):
        resp = json.loads(resp)
    return {
        "response": resp,
        "provider": row["provider"],
        "model": row["model"],
        "similarity": float(row["similarity"]),
    }


async def store(team_id, key, text, response, provider, model):
    if not settings.cache_enabled:
        return
    vec = await embed(text)
    if vec is None:
        return
    await pool().execute(
        """
        insert into cache_entries
          (team_id, prompt_key, query_text, embedding, response, provider, model, expires_at)
        values ($1,$2,$3,$4::vector,$5::jsonb,$6,$7, now() + ($8 || ' seconds')::interval)
        """,
        team_id, key, text[:2000], _vec_literal(vec), json.dumps(response), provider, model,
        str(settings.cache_ttl_seconds),
    )


async def hit_rate(team_id):
    row = await pool().fetchrow(
        """
        select count(*) filter (where cache_hit) as hits, count(*) as total
        from spend_ledger where team_id = $1 and created_at >= now() - interval '24 hours'
        """,
        team_id,
    )
    hits, total = int(row["hits"]), int(row["total"])
    return {"hits": hits, "total": total, "hit_rate": round(hits / total, 4) if total else 0.0}
