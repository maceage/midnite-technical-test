# Midnite Take-Home: Event Alerting API

A FastAPI service exposing `POST /event`, which ingests user actions
(deposits and withdrawals) and evaluates them against four alerting rules
aimed at detecting unusual account activity in a responsible-gaming context.

## Scope: the brief vs. production extras

**The brief's solution** is small: validate the payload (`models.py`), keep
per-user streaks and a 30-second deposit window (`state.py`), and evaluate
four pure rule functions (`rules.py`) with the thresholds in
`constants.py`. Reading those four files, plus *Assumptions and Ambiguity
Calls* below, covers everything the brief asks for.

**Beyond the brief**, added after reviewing what would break in production.
Each extra is optional or invisible to a client that sends exactly the
brief's payload, so the brief's curl example behaves as specified:

| Extra | Why | Where |
|---|---|---|
| Optional `event_id` retry de-duplication | A retried request would otherwise count twice and could fire code 30 falsely | `state.py`, `main.py` |
| Per-user time ordering (409) | Window pruning gives silently wrong totals if time goes backwards | `state.py` |
| Memory limits and eviction | A long-running in-memory process must not grow without bound | `state.py`, `config.py` |
| Optional API key; refuses to listen publicly without one | Anyone who can reach `/event` could post events or evict users | `main.py`, `config.py`, `__main__.py` |
| Single-process lock | `--workers N` would split state across processes and miss alerts | `lock.py` |
| JSON logs, `/metrics`, `/health`, `python -m alerting` | Alerts need a durable record; operators need visibility | `log.py`, `metrics.py`, `__main__.py` |

## How to Run

Requires Python 3.12+.

With [uv](https://docs.astral.sh/uv/) (uses the committed `uv.lock`):

```bash
uv sync --extra dev
uv run pytest                    # run the test suite
uv run ruff check .              # lint
uv run mypy                      # strict type check
uv run python -m alerting        # serve on 127.0.0.1:5000, JSON logs
```

Or with plain pip:

```bash
python -m venv .venv
source .venv/bin/activate        # .venv\Scripts\activate on Windows
pip install -e ".[dev]"
pytest
python -m alerting               # or: alerting
```

Then, using the example from the brief:

```bash
curl -XPOST http://127.0.0.1:5000/event -H 'Content-Type: application/json' \
  -d '{"type": "deposit", "amount": "42.00", "user_id": 1, "time": 0}'
```

Interactive API docs are at `http://127.0.0.1:5000/docs` (generated from
the Pydantic models; hidden when an API key is set). `GET /health` returns
`{"status": "ok"}`; `GET /metrics` serves Prometheus-format counters. CI
(`.github/workflows/ci.yml`) runs ruff, mypy and pytest on every push.

Run a **single process only**: state lives in memory, so the app takes a
lock at startup and refuses to start a second worker (`uvicorn --workers
N` fails fast rather than silently splitting state).

### Configuration

All optional, read from the environment at startup:

| Variable | Default | Meaning |
|---|---|---|
| `HOST`, `PORT` | `127.0.0.1`, `5000` | Listen address |
| `ALERTING_API_KEY` | unset | If set, `POST /event` and `/metrics` require a matching `X-API-Key` header (401 otherwise). Unset leaves them open, with a startup warning |
| `ALERTING_ALLOW_UNAUTHENTICATED` | unset | Without an API key, `python -m alerting` only listens on loopback; set to `1` to listen elsewhere anyway |
| `ALERTING_LOCK_FILE` | `<tmp>/midnite-alerting.lock` | Single-process lock; give each deliberately separate instance on a host its own |
| `ALERTING_MAX_TRACKED_USERS` | 100,000 | Users held in memory |
| `ALERTING_MAX_WINDOW_DEPOSITS` | 1,000 | Deposits one user may have in a 30-second window (429 beyond) |
| `ALERTING_MAX_REMEMBERED_EVENT_IDS` | 1,000 | Recent `event_id`s remembered per user |
| `ALERTING_MAX_STORED_ITEMS` | 1,000,000 | Deposits plus remembered ids across all users |

Rule thresholds (100, 200, 3, 30 seconds) are business rules, so they are
fixed in `constants.py` rather than configurable.

An event may include an optional `event_id` (1–64 characters) to make
retries safe:

```bash
curl -XPOST http://127.0.0.1:5000/event -H 'Content-Type: application/json' \
  -d '{"type": "withdraw", "amount": "150.00", "user_id": 1, "time": 5, "event_id": "abc-123"}'
```

## Design Overview

- **`models.py`** — Pydantic request/response schemas. All input validation happens here, declaratively.
- **`state.py`** — in-memory per-user state: streak counters, a rolling deposit window with a running total, the last event time and recent event ids; plus the store that holds users within the memory limits. All mutation lives here.
- **`rules.py`** — pure functions, `(event, state) -> alert code | None`. Rules never mutate state, so each is independently unit-testable.
- **`constants.py`** — event types, rule thresholds, input limits, default capacity limits and alert codes, with interpretation decisions documented beside them.
- **`config.py`** — the capacity limits and API key, read from environment variables.
- **`log.py`** — JSON log formatting and the logging config.
- **`metrics.py`** — Prometheus-format counters and gauges.
- **`lock.py`** — the single-process lock.
- **`main.py`** — glue only: authenticate, parse, de-duplicate, observe, evaluate, log, count, respond.
- **`__main__.py`** — the server entry point, including the refusal to listen publicly without a key.

The `/event` flow: check the API key → Pydantic validates → a repeated `event_id` returns its earlier response (or 409 if the payload differs) → `UserState.observe()` checks ordering and the window cap, then updates state → every rule is evaluated against post-update state → the store re-counts its memory budget → fired codes are logged and returned. One event may trigger several codes.

## Key Decisions

**Money is `Decimal`, end to end.** The brief sends `amount` as a string; `Decimal` rather than `float` avoids binary floating-point drift when summing deposits across the window.

**In-memory persistence, no database.** The brief leaves persistence open. Because `time` always increases, state is a compact summary (streaks + a small window), not full history. For a single-process service this is the simplest thing that works; the trade-off — state lost on restart, no horizontal scaling — is acceptable because both fixes (event sourcing, a shared store) are additive, and all mutation is isolated behind `StateStore`.

**Per-user isolation.** All state is keyed by `user_id`. Events from different users interleave freely without affecting each other's streaks, windows or clocks.

**Bounded memory.** Per-user caps alone don't bound memory, because they multiply by the number of users (100,000 users × 2,000 items is ~50 GB). So the store also enforces a total: at most 1,000,000 deposits plus remembered ids across all users. With every default limit full and every item at its largest, state measures 401 MiB (`scripts/measure_memory.py`). Over either the user or item limit, the least recently active users are evicted, and each eviction is logged. An evicted user's streaks, window and remembered ids are lost, so their next event starts fresh and a late retry would count again — a small loss of alert recall traded for bounded memory. A deposit beyond the per-user window cap gets 429 (code 123 fires long before that).

**Retries.** The brief's payload has no id, so a client retrying after a timeout would have its event counted twice — enough to fire code 30 falsely. With an optional `event_id`, a repeat of one of the user's last 1,000 ids returns the original response and changes nothing. A reused id with a *different* payload (type, time or amount) gets 409, since that's a client bug, not a retry. Amounts compare by value, so `150.0` and `150.00` match.

**Authentication.** With `ALERTING_API_KEY` set, `/event` and `/metrics` require a matching `X-API-Key` header, compared in constant time, and the API docs are not served. It's off by default so the brief's curl example works unchanged on `127.0.0.1`; startup logs a warning when it's off, and `python -m alerting` refuses to listen on any non-loopback address without a key unless `ALERTING_ALLOW_UNAUTHENTICATED=1`. `/health` is always open.

**Single process.** All state is in this process's memory, so a second worker would hold a separate copy and miss alerts. At startup the app takes an exclusive OS lock on `ALERTING_LOCK_FILE` and fails if another process holds it; with `uvicorn --workers 2` the second worker fails and uvicorn stops. The OS frees the lock if the process dies.

**Concurrency.** The handler is `async def` and does only in-memory CPU work with no `await`, so all store access happens on the event-loop thread and no lock is needed. If handlers were `def`, FastAPI would run them in a threadpool and the store would need a `threading.Lock`.

**Errors share one shape.** Every rejection uses FastAPI's 422 format, `{"detail": [{"type", "loc", "msg"}]}`, so clients parse one structure:

| Status | `type` | When |
|---|---|---|
| 422 | Pydantic's (e.g. `greater_than`) | Malformed JSON or schema violation |
| 401 | `invalid_api_key` | Missing or wrong `X-API-Key` (only when a key is configured) |
| 409 | `out_of_order` | `time` earlier than the user's previous event (with an `event_id`, the message notes it may be a retry of an id no longer remembered) |
| 409 | `event_id_reused` | Known `event_id` with a different payload |
| 429 | `window_full` | Deposit beyond the window cap; `ctx.retry_at` gives the event time when a slot frees, and `Retry-After` the same in seconds |

Rejected events never change state.

**Observability.** `/metrics` counts `/event` responses by status (401s and 422s included), alert codes fired and evictions by limit, and reports tracked users and stored items. It is written by hand to avoid a client-library dependency.

**Logs are JSON.** `python -m alerting` sends the app's and uvicorn's logs to stderr as one JSON object per line. Each alert is logged at WARNING with user_id, event_id, time, type, amount and codes. Amounts are included deliberately: an alert can't be investigated without them, and no personal details are logged. Logging is configured by the entry point, not on import.

**Testing.** Example tests pin each documented interpretation at its boundary. Two Hypothesis property tests check every response against a brute-force reference model that re-scans full history: one for the four rules, and one that also mixes in retries, changed retries, backwards times and the window cap. Both were confirmed to catch deliberate off-by-one changes in every rule and limit.

## Assumptions and Ambiguity Calls

The brief is intentionally open-ended; these are the interpretations I
made, each pinned by a named test:

1. **"Over 100" and "exceeds 200" are strict inequalities.** A withdrawal of exactly 100.00 does not alert (code 1100); a 30-second deposit total of exactly 200.00 does not alert (code 123).
2. **The 30-second window is the closed interval [t − 30, t].** Deposits exactly 30 seconds apart count toward the same total. With whole-second times this window spans 31 distinct values (t−30 … t), one more than a half-open (t − 30, t] reading. I chose the inclusive reading deliberately: it errs towards alerting. The boundary is tested both ways (t = 30 stacks; t = 31 prunes).
3. **"3 consecutive withdrawals" uses rolling semantics.** Once three consecutive withdrawals exist, every further consecutive withdrawal re-fires code 30 until a deposit breaks the run. The alternative — reset on firing, one alert per incident — is equally defensible; rolling was chosen because it has no hidden reset branch and because in a monitoring context under-alerting is the costly failure. The same rolling logic applies to code 300.
4. **Code 123 also re-fires.** Every deposit that leaves the window total above 200 fires 123, not just the one that first crosses it. It is evaluated only on deposits: a withdrawal is not deposit velocity.
5. **Withdrawals do not break the increasing-deposit streak (code 300).** The brief says withdrawals "can be ignored", so deposit, withdraw, deposit of increasing amounts counts as consecutive deposits. A deposit that is not *strictly* larger than the previous one restarts the run from itself, so only two further increases complete a new triple.
6. **Withdrawals do not reduce the 30-second deposit total.** The window tracks gross deposits only, since code 123 concerns deposit velocity, not net balance.
7. **Input validation is enforced, not just trusted.**
   - `type` must be `deposit` or `withdraw`; unknown fields are rejected (`extra="forbid"`).
   - `amount` must be positive, with at most 2 decimal places and 12 digits (up to 9,999,999,999.99). Amounts are money; without a bound, an amount like `"9e999999"` overflowed the window sum and returned 500. A numeric JSON `amount` is coerced to `Decimal` rather than rejected.
   - `user_id` must be positive. The brief only says it is an int; I treat 0 and negatives as invalid because database IDs normally start at 1 and 0 is commonly a sentinel. This is the one constraint that goes beyond the brief and is easy to relax.
   - `time` must be non-negative, and must not be earlier than the user's previous event (409). The brief says time always increases, so this should never fire for a well-behaved client. Equal times are allowed. Time is assumed to be in seconds, as "30-second window" implies.
8. **Multiple alert codes on one event.** A single event can trigger several rules; all codes are returned in a fixed order (1100, 30, 300, 123), which matches the brief's `[300, 123]` example.

## Limitations and What I'd Change Next

- Restart clears all state. The fix is replaying the event stream, which the derive-state-from-events design already permits.
- Single process only. Scaling out would need a shared store or sticky routing by `user_id`.
- Ordering is enforced per user, not globally, which is all the rules need.
- A single shared API key; per-client keys or mTLS would be the next step.
- Separate instances on one host need their own `ALERTING_LOCK_FILE`.

## Challenges Encountered

The four rules are individually simple; the difficulty was in the spec's ambiguities (streak resets, window boundaries, withdrawal interactions) and in deciding, for each failing test, whether the *code* or the *test* was wrong. The most instructive moments:

- **Order-dependent test failures from shared state.** Tests passed alone but failed together. The route took its store from a dependency that returned a module-level singleton, overriding the fresh store each test passed to the app factory. Having the route close over the factory's store fixed it.
- **Two bugs that looked like one.** A test expecting `[300, 123]` returned `[300]`: the streak update compared each deposit with itself, *and* the enum values for 300 and 123 were swapped. Fixing either alone still gave a plausible-looking partial failure.
- **Tests drifting from documented decisions.** Two of my own tests contradicted interpretations the suite had already pinned. Fixing them by re-reading the decision log, not by nudging assertions to match output, made the suite stronger.
- **Property tests that passed too easily.** The first property tests passed even with deliberate bugs in them, because random inputs rarely hit the exact boundaries or retried a forgotten id. Biasing the generators towards boundary values and older ids fixed that; checking that a test *fails* on a known bug proved as important as checking it passes.

The lesson: boundary tests that pin each documented interpretation turn "some tests fail" into a precise diff against a decision log. Several bugs were caught only by assertions on *exact* alert-code lists.

## Use of AI Tools

- **Proton Lumo** — scaffolding the module structure, drafting initial versions of the models, state, rules and tests, and discussing the ambiguity trade-offs (rolling vs reset-on-fire, the closed window boundary, Decimal everywhere).
- **Claude Code** — expanding the test suite, then several rounds of reviewing the solution against the brief and implementing the fixes: amount bounds (found an overflow that returned 500), per-user time ordering, a running window total, retry de-duplication, memory limits and their measurement, optional API key and safe defaults, the single-process lock, a common error shape, JSON logging, metrics, a health endpoint, configuration, the property tests, mypy, CI and these README updates.

I specified the design decisions, reviewed all generated code and debugged the failures described above. All code was read and understood before submission; the test suite is the evidence that behaviour matches the documented decisions.
