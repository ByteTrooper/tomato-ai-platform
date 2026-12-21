# Walkthrough notes

Twenty minutes, camera on, one attempt. These are the notes to rehearse from, in the order the
questions usually come.

## 1. The shape, in thirty seconds

"One Python service with six modules. The gateway is the hot path. The control plane owns teams,
keys, budgets and prompts. A queue carries traces to Postgres. An eval runner and a refund agent
both call the gateway like any other team would. One Postgres holds everything, with pgvector for
the semantic cache."

## 2. Where the hot path ends

"In `chat_completions`: authenticate, redact PII, check budgets, look in the cache, pick a
provider, stream it back. The hot path ends the moment the provider's response is returned to
the caller. Everything after that is either one indexed insert (the spend row) or a
`put_nowait` on the trace queue. Nothing after the response can slow a request, and a full queue
drops traces and counts them instead of blocking."

## 3. How the circuit breaker opens and closes

"Per provider, in `resilience.py`. Three numbers: failures, a threshold (4), and an open window
(20s). Every failed attempt calls `record_failure`; when failures reach the threshold the breaker
opens and `allow()` returns false, so that provider is skipped without a call. After the window
it goes half-open and lets exactly one probe through, because `half_open` is a flag: a success
resets failures and closes it, a failure re-opens it. It is per process, so with N replicas each
one protects itself; sharing it through Redis is the next step and it is written in
ARCHITECTURE.md."

## 4. How the cache is stopped from serving a wrong answer

"Three locks. The key is a hash of the model, the temperature, the system prompt and whether
tools are present, so a different prompt shape can never hit another's entries. The lookup is
scoped to the team, so one team's answer never reaches another. And the similarity threshold is
0.93 by default: below it we miss on purpose and pay for a fresh call. Every hit records its
similarity score in the trace, so a threshold that is too loose is visible in the data instead of
being a mystery. Tool-calling requests never use the cache at all."

## 5. What breaks first at 10x traffic

"The trace worker. It is one asyncio task draining one queue, and the writes are to Postgres. At
10x it saturates, the queue fills, and traces start being dropped (they are counted, not hidden).
The fix is Redis Streams with several workers. Second is the circuit breaker and the RPM window,
both in-process: they work per replica but do not share state, so a provider that is down looks
healthy to a replica that has not tried it yet. Third is trace volume in Postgres, which is where
ClickHouse would come in."

## 6. Where AI helped

"An AI agent wrote most of the first drafts: the gateway path, the adapters, the SQL, the docs.
The scope and the trade-offs were set by me and are in DECISIONS.md with the alternatives that
were rejected. The bugs in FAILURES.md were found by running the thing against live providers
and a live database, not by asking the model to review it. The two provider model retirements
were caught by listing the providers' own models endpoints."

## Files to have open

- `app/gateway/router.py` (the hot path)
- `app/gateway/resilience.py` (breaker)
- `app/gateway/cache.py` (the three locks)
- `app/traces/pipeline.py` (queue and worker)
- `docs/FAILURES.md` (what broke)

## 7. Why the eval report can refuse to print

"Every metric the eval runner computes is written to a table with the run id and the exact code
path that produced it. The report endpoint reads only that table. If a number in the run summary
has no row behind it, the report returns 409 and names the untraceable metric instead of printing
a number nobody can account for. I proved it by deleting one row and watching the report refuse.
It is a foreign-key check, not a model's opinion, which is the point: a number you cannot trace to
code that ran is a rumour."
