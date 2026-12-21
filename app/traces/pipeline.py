"""Async trace pipeline: gateway -> in-process queue -> trace store.

The request path only ever does a non-blocking put. If the queue is full the trace
is dropped and counted, because a slow trace store must never slow a completion.
"""
import asyncio
import json
import logging

from ..db import pool

log = logging.getLogger("tomato.traces")

QUEUE = None
DROPPED = 0
WRITTEN = 0


def start():
    global QUEUE
    if QUEUE is None:
        QUEUE = asyncio.Queue(maxsize=5000)
        asyncio.create_task(_worker())


def enqueue(trace):
    global DROPPED
    if QUEUE is None:
        return
    try:
        QUEUE.put_nowait(trace)
    except asyncio.QueueFull:
        DROPPED += 1


async def _worker():
    global WRITTEN
    while True:
        trace = await QUEUE.get()
        batch = [trace]
        while len(batch) < 50:
            try:
                batch.append(QUEUE.get_nowait())
            except asyncio.QueueEmpty:
                break
        try:
            async with pool().acquire() as conn:
                await conn.executemany(
                    """
                    insert into traces
                      (request_id, team_id, route_policy, provider, model, attempts,
                       fallback_used, cache_hit, status, http_status, latency_ms, upstream_ms,
                       prompt_tokens, completion_tokens, cost_inr, guardrails, error, timings)
                    values ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16::jsonb,$17,$18::jsonb)
                    """,
                    [
                        (
                            t["request_id"], t["team_id"], t.get("route_policy"), t.get("provider"),
                            t.get("model"), t.get("attempts", 0), t.get("fallback_used", False),
                            t.get("cache_hit", False), t.get("status", "ok"), t.get("http_status"),
                            t.get("latency_ms"), t.get("upstream_ms"), t.get("prompt_tokens", 0),
                            t.get("completion_tokens", 0), t.get("cost_inr", 0),
                            json.dumps(t.get("guardrails", {})), t.get("error"),
                            json.dumps(t.get("timings", {})),
                        )
                        for t in batch
                    ],
                )
            WRITTEN += len(batch)
        except Exception:
            log.exception("trace batch write failed, %d traces lost", len(batch))
        finally:
            for _ in batch:
                QUEUE.task_done()


def stats():
    return {
        "queued": QUEUE.qsize() if QUEUE else 0,
        "written": WRITTEN,
        "dropped": DROPPED,
    }
