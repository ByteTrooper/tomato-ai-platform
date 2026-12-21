"""The data plane: an OpenAI-compatible chat completions endpoint."""
import json
import time
import uuid

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse

from ..auth import Team, team_from_auth
from ..config import settings
from ..traces import pipeline as traces
from . import budget, cache, guardrails, policy
from . import shadow as shadow_traffic
from .http import borrowed
from .providers import by_model_name
from .resilience import backoff, breaker, is_retryable_status

router = APIRouter()


def chaos_failing(request):
    """X-Tomato-Chaos: fail-provider=groq[,gemini] makes us treat those as down."""
    raw = request.headers.get("x-tomato-chaos", "")
    failing = set()
    for part in raw.split(","):
        part = part.strip()
        if part.startswith("fail-provider="):
            failing.add(part.split("=", 1)[1].strip().lower())
    return failing


def _extract_schema(body):
    rf = body.get("response_format") or {}
    if isinstance(rf, dict):
        js = rf.get("json_schema") or {}
        if isinstance(js, dict) and isinstance(js.get("schema"), dict):
            return js["schema"]
    if isinstance(body.get("x_json_schema"), dict):
        return body["x_json_schema"]
    return None


def _usage_from(payload):
    usage = (payload or {}).get("usage") or {}
    return int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)


def _estimate_tokens(text):
    return max(1, len(text) // 4)


def _payload_for(provider, body, stream):
    payload = {k: v for k, v in body.items() if not k.startswith("x_")}
    payload["model"] = provider.model
    if stream:
        opts = dict(payload.get("stream_options") or {})
        opts["include_usage"] = True
        payload["stream_options"] = opts
    return payload


def _headers_for(provider):
    return {"Authorization": "Bearer " + provider.api_key, "Content-Type": "application/json"}


async def _record(team, request_id, provider_name, model, pt, ct, cost, estimated, cache_hit=False):
    t0 = time.perf_counter()
    await budget.record_spend(team.id, team.key_id, request_id, provider_name, model, pt, ct, cost, estimated, cache_hit)
    team.timings["spend_write"] = int((time.perf_counter() - t0) * 1000)


def _trace(team, request_id, **kw):
    base = {"request_id": request_id, "team_id": team.id,
            "timings": dict(getattr(team, "timings", {}) or {})}
    base.update(kw)
    traces.enqueue(base)


@router.post("/v1/chat/completions")
async def chat_completions(request: Request, team: Team = Depends(team_from_auth)):
    started = time.perf_counter()
    request_id = "req_" + uuid.uuid4().hex[:16]
    body = await request.json()
    stream = bool(body.get("stream"))
    requested_model = body.get("model") or "auto"
    messages = body.get("messages") or []
    failing = chaos_failing(request)

    # Shadow traffic: the caller can ask for a copy of this request to go to a
    # candidate model. It never changes or delays the answer; it is recorded and
    # compared afterwards. Streaming requests are not shadowed.
    shadow_model = (request.headers.get("x-tomato-shadow") or "").strip()
    if shadow_model and by_model_name(shadow_model) is None:
        return JSONResponse(status_code=400, content={"error": {
            "type": "unknown_shadow_model",
            "message": "X-Tomato-Shadow must name a model this gateway knows.",
            "models": sorted(p.model for p in policy.PROVIDERS.values())}},
            headers={"X-Request-Id": request_id})

    # 1. guardrails
    _t_guard = time.perf_counter()
    clean_messages, redactions = guardrails.redact_messages(messages)
    team.timings["guardrails"] = int((time.perf_counter() - _t_guard) * 1000)
    blocked = guardrails.blocked_topic(clean_messages, team.blocked_topics)
    if blocked:
        _trace(team, request_id, route_policy=team.policy, status="blocked", http_status=400,
               latency_ms=int((time.perf_counter() - started) * 1000),
               guardrails={"redactions": redactions, "blocked_topic": blocked})
        return JSONResponse(status_code=400, content={"error": {"type": "blocked_topic",
            "message": "This request was refused by the team topic policy.", "topic": blocked}},
            headers={"X-Request-Id": request_id})

    # 2. budgets and rate limits
    _t_budget = time.perf_counter()
    ok, info = await budget.check(team, team.key_id)
    team.timings["budget"] = int((time.perf_counter() - _t_budget) * 1000)
    if not ok:
        _trace(team, request_id, route_policy=team.policy, status="rejected", http_status=429,
               latency_ms=int((time.perf_counter() - started) * 1000), guardrails={"redactions": redactions})
        extra = {k: v for k, v in info.items() if k not in ("error", "message")}
        return JSONResponse(status_code=429, content={"error": {"type": info["error"], "message": info["message"], **extra}},
            headers={"X-Request-Id": request_id, "Retry-After": str(info.get("retry_after_seconds", 1))})

    # 3. semantic cache (non-streaming, no tools)
    cache_key = None
    last_user = next((m.get("content") for m in reversed(clean_messages)
                      if m.get("role") == "user" and isinstance(m.get("content"), str)), "")
    if settings.cache_enabled and not stream and not body.get("tools"):
        system_text = " ".join(m.get("content") for m in clean_messages
                               if m.get("role") == "system" and isinstance(m.get("content"), str))
        cache_key = cache.prompt_key(requested_model, body.get("temperature", 0.7), system_text, False)
        _t_cache = time.perf_counter()
        hit = await cache.lookup(team.id, cache_key, last_user)
        team.timings["cache_lookup"] = int((time.perf_counter() - _t_cache) * 1000)
        if hit is not None:
            cached = dict(hit["response"])
            pt, ct = _usage_from(cached)
            await _record(team, request_id, hit["provider"], hit["model"], pt, ct, 0.0, False, True)
            _trace(team, request_id, route_policy=team.policy, provider=hit["provider"], model=hit["model"],
                   status="cache_hit", http_status=200, cache_hit=True,
                   latency_ms=int((time.perf_counter() - started) * 1000),
                   prompt_tokens=pt, completion_tokens=ct, cost_inr=0,
                   guardrails={"redactions": redactions, "cache_similarity": round(hit["similarity"], 4)})
            cached["x_tomato"] = {"request_id": request_id, "provider": hit["provider"], "cache": "hit",
                                  "cache_similarity": round(hit["similarity"], 4), "cost_inr": 0.0}
            return JSONResponse(content=cached, headers={"X-Request-Id": request_id, "X-Tomato-Cache": "hit"})

    # 4. route
    order = policy.order_for(team.policy, requested_model, failing)
    if not order:
        return JSONResponse(status_code=503, content={"error": {"type": "no_providers",
            "message": "No LLM provider is configured."}})

    natural = policy.order_for(team.policy, requested_model, set())
    natural_first = natural[0].name if natural else None
    schema = _extract_schema(body)
    if stream:
        return StreamingResponse(
            _stream(order, body, clean_messages, team, request_id, started, redactions, natural_first),
            media_type="text/event-stream",
            headers={"X-Request-Id": request_id, "Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    return await _complete(order, body, clean_messages, team, request_id, started, schema, redactions,
                           cache_key, last_user, natural_first, shadow_model)


async def _complete(order, body, messages, team, request_id, started, schema, redactions, cache_key, last_user, natural_first, shadow_model=None):
    attempt_count = 0
    upstream_ms = 0
    last_error = None
    async with borrowed() as client:
        for index, provider in enumerate(order):
            cb = breaker(provider.name)
            if not cb.allow():
                last_error = {"type": "circuit_open", "provider": provider.name}
                continue
            for attempt in range(1, settings.max_attempts_per_provider + 1):
                attempt_count += 1
                payload = _payload_for(provider, body, False)
                payload["messages"] = messages
                t0 = time.perf_counter()
                try:
                    r = await client.post(provider.chat_url, headers=_headers_for(provider), json=payload)
                except httpx.HTTPError as exc:
                    cb.record_failure()
                    last_error = {"type": "network_error", "provider": provider.name, "message": str(exc)[:200]}
                    await backoff(attempt)
                    continue
                upstream_ms += int((time.perf_counter() - t0) * 1000)
                if r.status_code >= 400:
                    cb.record_failure()
                    last_error = {"type": "upstream_error", "provider": provider.name,
                                  "status": r.status_code, "body": r.text[:400]}
                    if is_retryable_status(r.status_code) and attempt < settings.max_attempts_per_provider:
                        await backoff(attempt)
                        continue
                    break
                cb.record_success()
                data = r.json()
                repaired = False
                if schema is not None:
                    content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                    valid, why = guardrails.validate_json(schema, content)
                    if not valid:
                        payload["messages"] = messages + [
                            {"role": "assistant", "content": content},
                            {"role": "user", "content": "That reply failed JSON schema validation: " + str(why) + ". Reply again with only valid JSON matching the schema."}]
                        try:
                            r2 = await client.post(provider.chat_url, headers=_headers_for(provider), json=payload)
                            if r2.status_code < 400:
                                data2 = r2.json()
                                content2 = ((data2.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                                if guardrails.validate_json(schema, content2)[0]:
                                    data = data2
                                    repaired = True
                        except httpx.HTTPError:
                            pass

                pt, ct = _usage_from(data)
                cost = provider.cost_inr(pt, ct)
                await _record(team, request_id, provider.name, provider.model, pt, ct, cost, False)
                if cache_key:
                    try:
                        await cache.store(team.id, cache_key, last_user, data, provider.name, provider.model)
                    except Exception:
                        pass
                _trace(team, request_id, route_policy=team.policy, provider=provider.name, model=provider.model,
                       attempts=attempt_count,
                       fallback_used=(index > 0 or provider.name != natural_first), status="ok", http_status=200,
                       latency_ms=int((time.perf_counter() - started) * 1000), upstream_ms=upstream_ms,
                       prompt_tokens=pt, completion_tokens=ct, cost_inr=cost,
                       guardrails={"redactions": redactions, "schema_repaired": repaired})
                if shadow_model:
                    primary_text = (((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or ""
                    shadow_traffic.schedule(
                        team=team, request_id=request_id, messages=messages, shadow_model=shadow_model,
                        primary_provider=provider.name, primary_model=provider.model,
                        primary_text=primary_text,
                        primary_ms=int((time.perf_counter() - started) * 1000),
                        max_tokens=body.get("max_tokens"))
                out = dict(data)
                out["x_tomato"] = {"request_id": request_id, "provider": provider.name, "model": provider.model,
                                   "route_policy": team.policy, "attempts": attempt_count,
                                   "fallback_used": (index > 0 or provider.name != natural_first), "cache": "miss", "cost_inr": cost,
                                   "schema_repaired": repaired, "guardrails": {"redactions": redactions}}
                return JSONResponse(content=out, headers={"X-Request-Id": request_id,
                    "X-Tomato-Provider": provider.name, "X-Tomato-Cache": "miss"})

    _trace(team, request_id, route_policy=team.policy, attempts=attempt_count, status="failed", http_status=502,
           latency_ms=int((time.perf_counter() - started) * 1000), upstream_ms=upstream_ms,
           guardrails={"redactions": redactions}, error=json.dumps(last_error)[:500] if last_error else None)
    return JSONResponse(status_code=502, content={"error": {"type": "all_providers_failed",
        "message": "Every provider in the route failed.", "last": last_error}},
        headers={"X-Request-Id": request_id})


async def _stream(order, body, messages, team, request_id, started, redactions, natural_first):
    """Streams SSE. Falls through to the next provider if one fails before the first token."""
    upstream_ms = 0
    last_error = None
    attempt_count = 0
    async with borrowed() as client:
        for index, provider in enumerate(order):
            cb = breaker(provider.name)
            if not cb.allow():
                last_error = {"type": "circuit_open", "provider": provider.name}
                continue
            attempt_count += 1
            payload = _payload_for(provider, body, True)
            payload["messages"] = messages
            t0 = time.perf_counter()
            try:
                async with client.stream("POST", provider.chat_url, headers=_headers_for(provider), json=payload) as r:
                    if r.status_code >= 400:
                        cb.record_failure()
                        text = (await r.aread()).decode()[:400]
                        last_error = {"type": "upstream_error", "provider": provider.name,
                                      "status": r.status_code, "body": text}
                        if is_retryable_status(r.status_code):
                            continue
                        break
                    cb.record_success()
                    first = True
                    usage = {"prompt_tokens": 0, "completion_tokens": 0}
                    text_len = 0
                    async for line in r.aiter_lines():
                        if first:
                            upstream_ms += int((time.perf_counter() - t0) * 1000)
                            first = False
                        if not line:
                            continue
                        if line.startswith("data: "):
                            chunk = line[6:]
                            if chunk.strip() == "[DONE]":
                                continue
                            try:
                                obj = json.loads(chunk)
                            except json.JSONDecodeError:
                                obj = None
                            if obj:
                                if obj.get("usage"):
                                    usage = obj["usage"]
                                for ch in obj.get("choices") or []:
                                    delta = ch.get("delta") or {}
                                    if isinstance(delta.get("content"), str):
                                        text_len += len(delta["content"])
                        yield (line + chr(10) + chr(10)).encode()
                    yield b": tomato-stream-end\n\n"
                    pt = int(usage.get("prompt_tokens") or 0)
                    ct = int(usage.get("completion_tokens") or 0)
                    estimated = False
                    if pt == 0 and ct == 0:
                        pt = _estimate_tokens(json.dumps(messages))
                        ct = _estimate_tokens("x" * text_len)
                        estimated = True
                    cost = provider.cost_inr(pt, ct)
                    await _record(team, request_id, provider.name, provider.model, pt, ct, cost, estimated)
                    _trace(team, request_id, route_policy=team.policy, provider=provider.name,
                           model=provider.model, attempts=attempt_count,
                           fallback_used=(index > 0 or provider.name != natural_first),
                           status="ok", http_status=200,
                           latency_ms=int((time.perf_counter() - started) * 1000), upstream_ms=upstream_ms,
                           prompt_tokens=pt, completion_tokens=ct, cost_inr=cost,
                           guardrails={"redactions": redactions, "usage_estimated": estimated})
                    return
            except httpx.HTTPError as exc:
                cb.record_failure()
                last_error = {"type": "network_error", "provider": provider.name, "message": str(exc)[:200]}
                continue

    _trace(team, request_id, route_policy=team.policy, attempts=attempt_count, status="failed", http_status=502,
           latency_ms=int((time.perf_counter() - started) * 1000), guardrails={"redactions": redactions},
           error=json.dumps(last_error)[:500] if last_error else None)
    err = {"error": {"type": "all_providers_failed", "message": "Every provider in the route failed.", "last": last_error}}
    yield ("data: " + json.dumps(err) + chr(10) + chr(10)).encode()
