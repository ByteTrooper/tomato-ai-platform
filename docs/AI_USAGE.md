# Where AI helped, and where it did not

The brief allows any AI tool and asks us to explain where and why. This is that log, kept as
the work happened.

## What AI was used for

An AI coding agent (Instinct) wrote the first draft of most files in this repository, under a
human-set architecture and scope. Specifically:

- **Scaffolding and wiring**: the FastAPI app factory, router registration, the Postgres schema
  and the async pool. Repetitive, low-judgement work where a mistake is caught by the app not
  starting.
- **The gateway request path**: auth, guardrails, budgets, cache lookup, routing, retries,
  backoff, circuit breaker, usage accounting, trace enqueue. Written from the brief's contract,
  then tested against both live providers.
- **Provider adapters**: translating to the OpenAI wire format for Groq and Gemini, including the
  `stream_options.include_usage` handling needed to account for streaming tokens.
- **SQL**: the control-plane and dashboard queries, including the percentile aggregates for p50
  and p95.
- **Docs**: this file, ARCHITECTURE.md, DECISIONS.md and FAILURES.md, from the decisions and the
  failures as they happened.
- **Test scripts**: the smoke tests that exercise cache hits, blocked topics, PII redaction, the
  RPM limiter, schema output and the agent's tool loop.

## What AI was not used for, and where its output was checked

- **Scope and architecture were chosen by a person** (one service, one Postgres, in-process
  queue) and written down in DECISIONS.md with the rejected alternatives. The AI proposed
  options; the trade-offs were picked deliberately.
- **Every failure in FAILURES.md was found by running the thing**, not by asking the model to
  review it. The `jsonb`-as-string bug and the `coalesce` type bug both came out of a smoke test
  against a live database, and the Render failures came out of a real deploy.
- **Numbers were verified against the providers**: model names were listed from each provider's
  own models endpoint after two of them turned out to be retired, and token counts come from the
  provider's usage block rather than from an estimate, except where a stream omits it (marked
  `usage_estimated` in the trace).
- **Costs are a stated approximation**, not a measurement: list prices in a config table and a
  fixed USD/INR rate. That is called out in the README rather than presented as billing truth.
- **Security-sensitive paths were deliberately kept simple**: API keys are stored as sha256
  hashes and shown once, no key material is logged, and PII is redacted before it reaches a
  provider or a log line.

## How to check any of this

- `docs/FAILURES.md` lists the real bugs and their fixes, with the error text.
- `docs/DECISIONS.md` lists the choices and what was rejected.
- The commit history in this repo is the build order, one meaningful step per commit.
- The smoke tests in `tests/` are the ones used during the build and can be re-run against any
  deployment.
