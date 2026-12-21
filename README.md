# Tomato AI Platform

An OpenAI-compatible LLM gateway that 40 product teams can share: one API, several
providers behind it, per-team keys, budgets, routing, a semantic cache, guardrails,
prompt versioning with evals, and async tracing. Plus a reference refund agent that
talks to models only through the gateway.

Built for the India AI Open 2026 Round 2 brief (AI Engineer, Scale).

Live: https://tomato-ai-platform.onrender.com (`/health`, `/docs`, `/admin?token=...`).

## What works today

| Area | Status |
| --- | --- |
| `POST /v1/chat/completions`, OpenAI-compatible, streaming and tool calls | working |
| Two providers behind one API (Groq, Gemini), per-team API keys | working |
| Routing policies (cheapest / fastest / quality), unknown models route by policy | working |
| Fallback on 429/5xx/timeouts, retries with backoff, per-provider circuit breaker | working |
| `X-Tomato-Chaos: fail-provider=<name>` | working |
| Per-team token and rupee budgets, per-key requests-per-minute, 429s | working |
| Semantic cache, per-team, threshold + TTL, hit-rate metric | working |
| PII redaction (phone, email, Aadhaar, PAN), blocked topics | working |
| JSON-schema output validation with one repair retry | working |
| Async trace pipeline, `/v1/traces`, `/v1/dashboard` (p50/p95, errors, spend) | working |
| Prompt registry with versions and promotion | working |
| Eval runner comparing prompt versions across models | working |
| Eval report auditor: every number carries its run id and the code path that computed it, and a number that cannot be traced is withheld | working |
| Admin UI (teams, keys, budgets, policies, spend) | working |
| Reference refund agent | working |

## Quickstart

```bash
python -m venv venv && . venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload
```

Open `/docs` for the API, `/health` for status.

Create a team and get a key:

```bash
curl -s -X POST localhost:8000/admin/teams -H "X-Admin-Token: $ADMIN_TOKEN" -H 'Content-Type: application/json' -d '{"name":"support","rpm":60,"budget_inr":200}'
```

Then call it exactly like OpenAI:

```bash
curl -s -X POST localhost:8000/v1/chat/completions -H "Authorization: Bearer $TEAM_KEY" -H 'Content-Type: application/json' -d '{"model":"auto","messages":[{"role":"user","content":"hello"}]}'
```

## Test hooks used by the contest tests

Enabled when `ENABLE_EVAL_HOOKS=true`.

- `POST /api/eval/team` with optional `{"rpm", "budget_inr", "blocked_topics"}` creates a team
  and returns `{"api_key": "..."}`.
- `GET /api/eval/providers` returns `{"providers": ["gemini","groq"]}`, the names the chaos
  header accepts.
- Any unknown model name, including `auto`, routes by the team policy.

## Endpoints

| Endpoint | Auth | What it does |
| --- | --- | --- |
| `POST /v1/chat/completions` | team key | The gateway |
| `GET /v1/models` | none | Provider names plus `auto` |
| `GET /v1/usage` | team key | Tokens, spend, budget, cache hit rate this month |
| `GET /v1/traces`, `/v1/dashboard` | team key | Request traces and aggregates |
| `POST /admin/teams`, `GET /admin/teams`, `PATCH /admin/teams/{id}` | admin token | Control plane |
| `GET /health` | none | Liveness plus circuit and queue state |

## Design in one paragraph

The gateway is a single FastAPI service. A request is authenticated by hashed team key,
redacted for PII, checked against the team topic policy and budgets, then looked up in the
semantic cache. On a miss it is routed to a provider by policy, with retries, backoff and a
circuit breaker, and the reply streams straight back to the caller. Usage goes to a spend
ledger, and a trace is pushed onto an in-process queue that a background worker drains into
Postgres, so tracing never sits on the hot path. Postgres (Neon, with pgvector) holds teams,
keys, spend, traces, prompts, eval runs and cache vectors.

More detail: [ARCHITECTURE.md](ARCHITECTURE.md). Decisions and rejected alternatives:
[docs/DECISIONS.md](docs/DECISIONS.md). Bugs hit while building: [docs/FAILURES.md](docs/FAILURES.md).
Where AI helped: [docs/AI_USAGE.md](docs/AI_USAGE.md).

## Known limitations

- The circuit breaker and the rate-limit window are per process. One instance today; more
  than one would need shared state (Redis), which is the first thing that breaks at 10x.
- The trace queue is in-process. On restart, queued traces are lost.
- Prices are list prices in a config table, converted at a fixed USD/INR rate.
- Streaming usage comes from the provider's final usage chunk; if a provider omits it, the
  trace is marked `usage_estimated`.
