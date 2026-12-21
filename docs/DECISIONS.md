# Decisions

Every choice that mattered, why, and what was rejected.

## One Python service, modular inside

**Chosen:** a single FastAPI app with clear modules (gateway, control, traces, evals, agent, ui).
**Rejected:** five deployed services, one per box in the brief.
**Why:** the brief asks for a gateway, a control plane, an async trace pipeline, an eval runner
and a reference app. Those are real boundaries and they exist in the code as separate modules
with their own request paths, but deploying them as five free services would add cold starts,
five build pipelines and five places to break, for no scored benefit. The trade-off is written
in ARCHITECTURE.md, including what would move first at 10x traffic.

## Python, not Go or Node

**Chosen:** Python with async httpx.
**Rejected:** Go for the gateway, which would have the lowest per-request overhead.
**Why:** breadth of scored requirements beats raw throughput here, and the one performance
number the brief asks for is gateway overhead p95 under 50ms with provider time excluded,
which a Python proxy can meet. Python also keeps the eval runner and the agent in the same
language as the gateway, so there is one mental model to explain.

## One Postgres for everything

**Chosen:** Neon Postgres with pgvector: teams, keys, spend, traces, prompts, evals, cache vectors.
**Rejected:** Redis for limits and cache, Qdrant for vectors, ClickHouse for traces.
**Why:** every extra store is another free-tier account, another credential and another thing to
explain under questioning. Postgres with pgvector covers all of it at this volume. The honest
cost is that traces and vector search are not where they would be at scale, and that is stated
in the trade-offs rather than hidden.

## Both providers behind the OpenAI wire format

**Chosen:** Groq and Gemini, both called through their OpenAI-compatible endpoints.
**Rejected:** provider SDKs, which would have meant one adapter per provider.
**Why:** one adapter, one payload shape, one streaming parser. The chaos header and the fallback
logic then have a single code path to test instead of one per provider.

## Semantic cache keyed on prompt shape plus team

**Chosen:** cache key is a hash of model, temperature, system prompt and tool presence; the
lookup is a per-team cosine similarity search above a configurable threshold with a TTL.
**Rejected:** exact-match caching, which is trivial but does not answer the brief's question
about a semantic cache, and a global cache, which would leak one team's answer to another.
**Why:** the brief asks for a hit rate and for no wrong answers served. The threshold is the
safety dial, every hit records its similarity score in the trace, and tool-calling requests are
never served from cache.

## In-process trace queue

**Chosen:** an asyncio queue with a batching worker writing to Postgres.
**Rejected:** Kafka or Redis Streams.
**Why:** the requirement is that tracing never blocks a request, not that the queue is
distributed. `put_nowait` guarantees that, a full queue drops traces and counts them, and one
fewer service means one fewer thing to explain. The upgrade path is written down.

## Server-rendered admin console

**Chosen:** HTML rendered by the app, no build step.
**Rejected:** a React SPA.
**Why:** an admin UI that needs its own build and deploy pipeline is another failure surface
for a bonus-point feature. The console does the four things the brief names: teams, keys,
budgets and policies, plus spend per team.

## Deterministic eval scoring

**Chosen:** the eval runner scores by expected-substring match by default, and records accuracy,
p50 latency and cost per variant and model.
**Rejected:** an LLM judge.
**Why:** an LLM judge costs money per case and adds a second model's judgement to explain.
Deterministic scoring is reproducible, which matters more when the point is comparing prompt v1
against v2 across two models.

## Prices in a config table, rupees at a fixed rate

**Chosen:** per-provider USD list prices in `config.py`, converted at a configurable USD/INR rate.
**Rejected:** reading provider billing APIs.
**Why:** providers do not return per-request cost, and a billing API adds credentials and lag.
The number is an estimate and the ledger says so; budgets enforce against it consistently.

## The eval report refuses numbers it cannot trace

**Chosen:** every eval metric is written to `eval_metrics` with the run id, the variant, the model
and the code path that computed it, and the report endpoint withholds the whole report with a 409
if any number lacks that provenance.
**Rejected:** printing the summary and hoping the numbers are right, and an LLM judge reviewing
the report.
**Why:** a metric you cannot trace to code that ran is a rumour, and a rumour in a report is worse
than a missing line. The check is deterministic, costs nothing, and is provable: deleting one row
makes the report refuse.

## Shadow traffic in the background, compared by string similarity

**Chosen:** a request may carry `X-Tomato-Shadow: <model>`. The gateway answers the caller
exactly as it would have, and a background task sends the same messages to the named model,
then stores both answers, both latencies and a similarity score in `shadow_results`. The
console shows the last five comparisons and the mean similarity; `GET /v1/shadow/report`
returns the same for a team.
**Rejected:** calling both models before answering (doubles latency and doubles provider
spend for every request), and using a model to judge the two answers.
**Why:** a shadow copy is only useful if it is free to the caller, so it must not sit on the
response path. The score is `difflib.SequenceMatcher` ratio, which is deterministic and
reproducible, for the same reason the eval auditor refuses a number it cannot trace: a
model judging a model produces a number nobody can re-derive. The known weakness is that
string similarity punishes a correct answer phrased differently, which is why the console
shows the excerpts next to the score and the score is a prompt to read them, not a verdict.

