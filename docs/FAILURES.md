# What broke, and how it was fixed

Kept while building, because the walkthrough asks exactly this.

## 1. Team creation returned 500: `column "rpm" is of type integer but expression is of type text`

**Symptom:** `POST /api/eval/team` failed before it created anything.
**Cause:** the insert used `coalesce($2, $7)` so Postgres inferred the parameters as text from the
fallback literal, then refused to write text into an integer column.
**Fix:** cast every coalesced parameter to its column type (`$2::int`, `$3::numeric`, `$5::text[]`).
**Lesson:** asyncpg sends untyped parameters; a `coalesce` chain hides the type from the planner.

## 2. Cache hits crashed with `dictionary update sequence element #0 has length 1`

**Symptom:** the second identical request returned 500, and only when the cache had a row for it.
**Cause:** asyncpg returns `jsonb` as a string, and the code did `dict(row["response"])`, which
treats the string as an iterable of characters.
**Fix:** `json.loads` the column before using it, in both the cache lookup and the traces API.
**Lesson:** the cache path is the least exercised path, so it is the one that breaks in
production-shaped testing rather than in the first request.

## 3. A rate-limit test that passed for the wrong reason

**Symptom:** request 2 of an RPM-2 team returned 500 instead of 200.
**Cause:** not the limiter at all: the second request was an identical prompt, so it took the
cache path and hit bug 2.
**Fix:** bug 2's fix, plus a test that uses a distinct prompt per request so the limiter is
measured and not the cache.
**Lesson:** a failing test can be reporting a different component's bug.

## 4. Render build failed twice

**Symptom 1:** `Exited with status 1 while building your code` with no useful line.
**Cause:** the default Python on the builder was newer than the wheels we needed.
**Fix:** `.python-version` pinned to 3.12.7.
**Symptom 2:** the app started and then died with
`RuntimeError: Form data requires "python-multipart" to be installed`.
**Cause:** the admin console uses `Form(...)` for its forms; the dependency was installed in the
dev environment but missing from `requirements.txt`.
**Fix:** added `python-multipart` and redeployed.
**Lesson:** a dependency that only the admin UI needs still has to be in the deploy manifest, and
"works on my machine" was literally the gap.

## 5. A provider model that had been retired

**Symptom:** Groq returned an error for `llama-3.3-70b-versatile`.
**Fix:** listed the live models on the account and switched to `openai/gpt-oss-120b`.
**Same day, Gemini:** `gemini-2.5-flash` returned 404 "no longer available to new users", and
`gemini-3.5-flash` returned 503 "high demand" on the first try.
**Fix:** moved to `gemini-3.5-flash-lite`, and made the model name configuration rather than a
constant, so a retirement is an env change and not a code change.

## 6. Wrong login page for the contest portal

**Symptom:** entering the registered email and phone on `authentication.acciojob.com` led to
"Create your account" rather than a login.
**Cause:** that is AccioJob's course site; the contest portal is a different app at
`indiaaiopen.acciojob.com` with its own phone-OTP sign-in.
**Fix:** found the real login link on the contest landing page.
**Lesson:** two products, two auth systems, and the first one you find is not necessarily the
one that has your account.
