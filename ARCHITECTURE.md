# Architecture

## Services

The request path, top to bottom:

1. team code calls `POST /v1/chat/completions` on the gateway (data plane)
2. the gateway picks a provider: Groq or Gemini, both OpenAI-compatible
3. on success the reply streams back to the caller
4. usage goes to the spend ledger, a trace goes to the in-process queue
5. a background worker drains the queue into Postgres

Around that:

- **Control plane** (`app/control/api.py`): teams, keys, budgets, policies, usage.
- **Trace pipeline** (`app/traces/pipeline.py`): `queue.put_nowait` on the hot path, a worker
  batches up to 50 traces per insert, a full queue drops traces and counts them instead of
  blocking a completion.
- **Read side** (`app/traces/api.py`): traces and dashboard aggregates (p50, p95, error rate,
  spend, cache hit rate, per-provider breakdown).
- **Reference agent** (`app/agent/refund.py`): a refund agent with tools over a mock orders
  table that reaches models only through the gateway, with its own team key.
- **Store**: Postgres on Neon, with pgvector for cache vectors.

## Request path

1. `Authorization: Bearer <team key>` is hashed and looked up. Unknown or revoked returns 401.
2. Guardrails: PII is redacted from every message before anything else sees it, and the team's
   blocked topics are checked. A blocked request stops here with 400.
3. Budgets: a per-key sliding minute window for RPM, then monthly token and rupee totals from
   the spend ledger. Over either limit returns 429 with `Retry-After`.
4. Semantic cache: for non-streaming, tool-free requests, the last user message is embedded and
   compared within the team, the prompt shape and the model. Above the threshold the stored
   completion returns with `X-Tomato-Cache: hit`.
5. Routing: the team policy orders providers. A concrete model name pins its provider first.
   The chaos header removes named providers for that request only.
6. Attempts: bounded retries with exponential backoff on 429/5xx/timeouts, plus a per-provider
   circuit breaker (closed, then open after N failures, then a half-open probe).
7. Accounting: provider token counts become rupees from one price table, written to
   `spend_ledger`.
8. Tracing: one row per request, written asynchronously.

## Data model

| Table | Purpose |
| --- | --- |
| `teams` | name, rpm, budget_inr, monthly_tokens, blocked_topics, policy |
| `api_keys` | sha256 key hash, prefix, team |
| `spend_ledger` | one row per completed request: provider, tokens, cost, cache flag |
| `traces` | one row per request: route, provider, attempts, timings, guardrail facts |
| `cache_entries` | per-team, per-prompt-shape embedding plus the stored completion |
| `prompts`, `prompt_versions` | registry with versions and status |
| `eval_datasets`, `eval_cases`, `eval_runs`, `eval_results` | eval data and comparisons |

## Trade-offs, and what breaks at 10x

- **In-process queue instead of Kafka or Redis Streams.** Right for one node: no extra service,
  no network hop, and the request path cannot block. At 10x the single worker is the bottleneck
  and a restart loses queued traces, so the queue moves to Redis Streams and workers scale out.
- **Circuit breaker state per process.** Fine for one gateway. With N replicas each learns
  provider health separately, which is acceptable because each replica protects itself, but
  global recovery is slower; shared state in Redis is the next step.
- **RPM window per process.** Same reasoning; a per-key Redis counter is the upgrade.
- **Postgres for traces instead of ClickHouse.** Simple and free; at volume, trace writes and
  dashboard percentile queries are the first thing to move.
- **Provider embeddings rather than a local model.** One less service, at the cost of a network
  call on cache lookups; a local model is the obvious swap.
- **No streaming for cache hits.** Cached responses return whole; replaying a stream from a
  cached body is possible but not worth the complexity yet.
