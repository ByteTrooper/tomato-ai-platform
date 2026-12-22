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
| Admin UI (teams, keys, budgets, policies, spend, traces, prompts, evals, shadow comparisons) | working |
| Reference refund agent | working |
| Per-request timings on every trace (auth, guardrails, budget, cache, spend write) | working |
| Shadow traffic to a candidate model with a deterministic comparison report | working |
| MCP server over the gateway (bonus) | working, `mcp_server/` |

## Quickstart

```bash
python -m venv venv && . venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --reload
```

Open `/docs` for the API, `/health` for status.

Nothing on the live link needs a login to try it: the landing page has a try-it box that works
without a key, the console at `/admin` is read-only for anyone, and the refund agent at `/agent`
takes a question and nothing else. Changing anything in the console needs an admin token, which
is deliberately not published in this repo; `.env.example` shows where it goes.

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
| `GET /v1/shadow/report` | team key | Shadow comparisons and their similarity scores |

## Shadow traffic

Set `X-Tomato-Shadow: <model>` on a chat completion and the gateway also sends a copy to that
model. The caller's answer and latency are untouched: the copy runs in a background task after
the response is ready. Both answers, both latencies and a deterministic similarity score land in
`shadow_results`, readable at `GET /v1/shadow/report` and visible in the console.

```
curl -s https://tomato-ai-platform.onrender.com/v1/chat/completions \
  -H "Authorization: Bearer $TOMATO_KEY" -H "Content-Type: application/json" \
  -H "X-Tomato-Shadow: gemini-3.5-flash-lite" \
  -d '{"model":"auto","messages":[{"role":"user","content":"Name one citrus fruit."}]}'
```

Streaming requests are not shadowed: the copy would need the stream finished and buffered
first, and pretending otherwise would be a worse lie than the limitation. An unknown model name
in the header is a 400, not a silent no-op.

## Load: what 50 concurrent streams actually did

Method. A dedicated team (`loadtest`, policy `fastest`) so the load cannot touch the budget
the judged tests use. 50 concurrent streaming chat completions, `max_tokens` 24, ten different
prompts with a unique case number each, driven from a stdlib script that records wall clock per
request. The gateway's own traces for the same window give the second half of the measurement:
`latency_ms` is what the caller waited, `upstream_ms` is the time spent inside the provider, and
the difference is the gateway's own overhead.

Result, 21 Dec 21:21 IST, before the connection-pooling fix below:

| measure | p50 | p95 |
| --- | --- | --- |
| caller wall clock | 10.5 s | 13.8 s |
| gateway `latency_ms` | 10.5 s | 13.8 s |
| provider `upstream_ms` | 3.7 s | 6.4 s |
| gateway overhead (difference) | 6.8 s | 8.4 s |

Throughput 2.83 req/s over 17.7 s for 50 requests. Of 51 traces, 30 completed and 21 were
refused. The refusals were not a gateway bug: the last provider tried answered 429 with
`generate_content_free_tier_requests` exceeded, which is the free tier running out, and the
breaker plus the fallback chain turned that into a clean refusal instead of a hang.
19 requests used the fallback provider and 24 needed more than one attempt.

So the honest answer to "what breaks first at 10x" is: the providers' free-tier quota, not the
gateway. Behind that, the gateway's own overhead had three visible parts: retry backoff (counted
as gateway time because it is the gateway waiting), a single worker on a 0.1 CPU free instance,
and a fresh TLS handshake per outbound call.

That last one is fixed in this commit. `app/gateway/http.py` now holds one shared
`httpx.AsyncClient` per process with keepalive, used by the provider calls and by the cache
embedding, instead of building a new client per call. The cache embedding also fails open now:
if the embedding call is rate limited or slow, the request goes to the provider rather than
failing, because a cache is an optimisation and must never be the reason a completion errors.

After the fix, a 10 request burst on the same team, all served by groq:

| measure | p50 | p95 |
| --- | --- | --- |
| caller wall clock | 1.20 s | 1.64 s |
| gateway `latency_ms` | 662 ms | 1.89 s |
| provider `upstream_ms` | 518 ms | 682 ms |
| gateway overhead (difference) | 137 ms | 1.62 s |

That is the number to quote: the gateway adds about 137 ms at the median and the provider is
the rest. The p95 overhead of 1.62 s is one request paying for a fresh connection, which is
what the pooling fix removes from the steady state.

Read the two tables as directional, not as a controlled experiment: the first ran at 50
concurrent with the provider quota already running out, the second at 10 concurrent after the
quota was spent, so the difference is the fix plus the load plus the provider's mood. A clean
before and after at the same concurrency needs a day when the free tier has quota left, and
that is the first thing to re-run. The load test is also what spent the quota, which is why the
demo path and the judged paths have their own counters and this team exists on its own budget.

## Where the gateway's milliseconds go

The trace carries a `timings` object with the time spent in each phase, so the overhead is a
breakdown rather than one number. Measured on a 10 request burst, after the fixes below:

| phase | p50 | p95 |
| --- | --- | --- |
| auth (key lookup, month spend) | 103 ms | 832 ms |
| guardrails (redaction, topic, schema) | 0 ms | 0 ms |
| budget (rate limit, budget check) | 0 ms | 0 ms |
| cache lookup | skipped while the embedding breaker is open | |
| spend write | 5 ms | 7 ms |
| everything inside the handler (latency - upstream) | 35 ms | 784 ms |

Three changes got it there, each one visible in the trace:

1. The key lookup and the month-to-date spend are one query now, not two. `auth` was the
   largest single phase.
2. The cache embedding call has a circuit breaker. The embedding provider sits on the hot path,
   and when it is rate limited or down the breaker opens and the cache is skipped entirely
   instead of paying for a round trip that is going to fail. The request still goes to the
   provider: a cache only ever saves work, it never blocks one.
3. The database pool keeps four connections warm. With one warm connection a burst made the
   pool open new connections to Neon and every one paid for TCP, TLS and auth; that is what the
   832 ms tail in `auth` is.

The brief's bar is gateway overhead p95 under 50 ms with provider time excluded. At the median
this is met (35 ms). At p95 it is not yet, and the honest reason is connection setup under a
burst on a single 0.1 CPU free instance: the first requests after a deploy or a quiet period pay
for a new connection. The next step is pre-warming the pool and re-measuring at 50 concurrent on
a day the provider quota has room. Until then these are the numbers a judge should hold me to.

## Tests

`python -m unittest discover -s tests -v` runs the unit tests. They need no network, no
database and no API keys, so they run anywhere the app imports: routing policy (cheapest,
fastest, quality, a pinned model, and the chaos header), PII redaction including inside tool
call arguments, blocked topics, JSON schema validation, and the circuit breaker opening,
half-opening and closing again.

Writing them found a real bug: the `fastest` policy sorted by price, which made it an alias
for `cheapest`. It now sorts by the provider's configured `latency_ms`, and
`test_fastest_goes_by_latency_not_price` fails if that ever regresses.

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

## MCP server (bonus)

`mcp_server/tomato_mcp.py` speaks the Model Context Protocol over stdio, so an MCP client can ask
the platform questions in plain language. It is stdlib only: no SDK, no extra dependency.

```
TOMATO_BASE_URL=https://tomato-ai-platform.onrender.com TOMATO_API_KEY=tmt_... \
  python mcp_server/tomato_mcp.py
```

Tools it exposes: `list_models`, `ask_gateway` (one completion through the gateway, so the client's
question is budgeted, guarded and traced like any other caller), `team_spend` (24 hour spend,
latency, error rate, cache hit rate, fallbacks), and `eval_report` (the audited report for a run,
which refuses rather than print an untraceable number).

Point a client at it, for example Claude Desktop:

```json
{"mcpServers": {"tomato": {"command": "python", "args": ["/absolute/path/mcp_server/tomato_mcp.py"],
  "env": {"TOMATO_BASE_URL": "https://tomato-ai-platform.onrender.com", "TOMATO_API_KEY": "tmt_..."}}}}
```

`python mcp_server/tomato_mcp.py --selftest` runs the protocol handlers against a stub gateway,
with no network and no key, and `tests/test_mcp.py` runs the same check as part of the suite.

## Staying awake on a free instance

Render's free web services spin down after 15 idle minutes. The next request then waits for
the container to boot, and if the edge gives up before the app is listening it answers 502.
A judge clicking once and seeing a 502 is a lost demo, so the service is kept warm on purpose.

Two layers, because one was not enough:

1. **An external pinger (the reliable layer).** cron-job.org runs `GET /health` every 10
   minutes, around the clock, from outside Render and outside GitHub. Ten minutes is inside
   Render's 15 minute idle window, and 10 minute pings for a month come to roughly 744 of the
   750 free instance hours, so it does not push the account over.
2. **GitHub Actions keep-warm (best effort).** `.github/workflows/keepwarm.yml` pings the
   same endpoint on two offset schedules. GitHub throttles scheduled workflows on quiet
   repositories: on 21 Dec this workflow was created at 18:59 IST and had run exactly once by
   20:37 IST, which is why layer 1 exists. The job never fails on purpose. A failed job emails
   the account owner, and a keep-warm is not worth an inbox.

**What actually happened on 21 Dec.** The service answered 502 on the landing page and on the
console at about 20:30 IST. Render's Events tab shows no deploy, restart or crash after the
14:49 IST deploy, and the last keep-warm ping was 19:29 IST, so the instance had gone to sleep
with nothing waking it. The first request after that took 17.5 s and answered 200; every
request after it took about 0.25 s. Nothing in the app was broken. The fix was a pinger that
does not depend on GitHub's scheduler.

**Restart path if it ever goes down again**, in order of preference:

- Render dashboard, service `tomato-ai-platform`, **Manual Deploy -> Deploy latest commit**.
  Rebuilds and restarts the current commit in about 100 seconds. No code change, no config.
- Render dashboard, **Events -> Rollback** on the previous "Deploy live" event. Instant, and it
  is the right move if the newest deploy is the thing that broke.
- Last resort: `curl https://tomato-ai-platform.onrender.com/health`. If that answers 200 with
  `"database":"ok"`, the app is fine and the problem was only the cold start.

## Known limitations

- The circuit breaker and the rate-limit window are per process. One instance today; more
  than one would need shared state (Redis), which is the first thing that breaks at 10x.
- The trace queue is in-process. On restart, queued traces are lost.
- Prices are list prices in a config table, converted at a fixed USD/INR rate.
- Streaming usage comes from the provider's final usage chunk; if a provider omits it, the
  trace is marked `usage_estimated`.
- The first request after the free instance has been asleep is slow (17.5 s measured on 21 Dec)
  or can be refused with a 502 by the edge. The external keep-warm pinger above is what stops
  that from happening in normal hours; it is a workaround for the free tier, not a design.
