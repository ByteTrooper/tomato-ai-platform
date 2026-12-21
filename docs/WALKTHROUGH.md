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

## 8. What breaks first at 10x

"The honest answer from the load test is the providers' free-tier quota, not the gateway. At 50
concurrent streams the last provider tried answered 429 with the free-tier quota metric named in
the body, and the fallback chain plus the breaker turned that into a clean refusal instead of a
hang: 30 of 51 requests completed, 19 used the fallback provider. Underneath that, the gateway's
own overhead was p50 6.8 s on the first run, and the per-phase timings on every trace showed why:
two round trips to Postgres for the key and the budget, a pool with one warm connection so a
burst paid for new connections, and a TLS handshake per outbound call. Fixing those three took
the handler's own overhead to p50 35 ms. What is still not met is the p95 under 50 ms bar: the
tail is connection setup on a single 0.1 CPU free instance, and the next step is pre-warming the
pool and re-measuring at 50 concurrent on a day the provider quota has room. The README says the
same thing, including that a judge should hold me to the better number when it exists."

## 9. Shadow traffic, if asked how to switch models safely

"A request can carry X-Tomato-Shadow with a candidate model. The caller gets the same answer at
the same speed; the copy runs after the response is ready, and both answers, both latencies and a
deterministic similarity score are stored. The console shows the last five comparisons and the
mean. The score is difflib, not a model judging a model, so it can be re-derived. Its weakness is
real: two correct answers phrased differently score low, which is why the excerpts sit next to the
score and the score is a prompt to read them, not a verdict."

## 10. Rehearsal: twenty minutes, one sitting

Run it out loud twice before submitting. Camera and mic on, one attempt, so the first minute
matters most.

| time | what | what is on screen |
| --- | --- | --- |
| 0:00-1:30 | the problem in one sentence, what was built in one sentence, one number that shows it works | landing page |
| 1:30-4:00 | ask the try-it box one real question; open the console; point at a trace with its timings | landing, console |
| 4:00-5:00 | run the refund agent on order 4471 and say why the tools are the interesting part | /agent |
| 5:00-9:00 | the four questions: where the hot path ends, how the breaker opens and closes, how the cache is stopped from serving a wrong answer, what breaks first at 10x | router.py, resilience.py, cache.py, README load section |
| 9:00-13:00 | what broke and how it was fixed: the fastest policy that sorted by price, the embedding failure that failed a request, the per-request TLS client, the pool tail, the 502 from the sleeping instance, two retired model names | FAILURES.md |
| 13:00-15:30 | where AI helped and where it did not, with the honest line about drafts versus decisions | AI_USAGE.md |
| 15:30-18:00 | limits: one worker, per-process breaker, free-tier quota, string-similarity shadow score, and what I would do next | README known limitations |
| 18:00-20:00 | stop talking, invite questions | |

Things to say plainly if asked and not before: the free tier is the reason for the keep-warm
pinger, both providers are free tier, and the load test is what exhausted gemini's daily quota,
which is why the demo can fall back to groq.

## 11. Three lines for the portal

> Tomato is an LLM gateway: one OpenAI-compatible endpoint in front of two live providers, with
> policy routing, fallback and a circuit breaker, per-team budgets and rate limits, a semantic
> cache, PII redaction and topic guardrails, versioned prompts with eval runs that promote without
> a deploy, async traces with p50/p95 and spend per team, and a refund agent that can only reach
> models through the gateway.
>
> Live: https://tomato-ai-platform.onrender.com (console at /admin, agent at /agent), source:
> https://github.com/ByteTrooper/tomato-ai-platform
>
> Built solo in the window. Decisions and the alternatives rejected are in docs/DECISIONS.md,
> every failure hit on the way is in docs/FAILURES.md, and where AI helped is in docs/AI_USAGE.md.
