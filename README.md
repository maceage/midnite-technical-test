# Midnite Take-Home: Event Alerting API

A FastAPI service exposing `POST /event`, which ingests user actions
(deposits and withdrawals) and evaluates them against four alerting rules
aimed at detecting unusual account activity in a responsible-gaming context.

## How to Run

Requires Python 3.12+.

With [uv](https://docs.astral.sh/uv/) (uses the committed `uv.lock`):

```bash
uv sync --extra dev
uv run pytest                    # run the test suite
uv run ruff check .              # lint
uv run mypy                      # strict type check
uv run uvicorn alerting.main:app --port 5000
```

Or with plain pip:

```bash
python -m venv .venv
source .venv/bin/activate        # .venv\Scripts\activate on Windows
pip install -e ".[dev]"
pytest
uvicorn alerting.main:app --port 5000
```

Then, using the example from the brief:

```bash
curl -XPOST http://127.0.0.1:5000/event -H 'Content-Type: application/json' \
  -d '{"type": "deposit", "amount": "42.00", "user_id": 1, "time": 0}'
```

Interactive API docs are available at `http://127.0.0.1:5000/docs`
(generated from the Pydantic models by FastAPI). `GET /health` returns
`{"status": "ok"}` for liveness checks. CI (`.github/workflows/ci.yml`)
runs ruff, mypy and pytest on every push.

Optionally, an event may include an `event_id` (1–64 characters) so client
retries are safe — see *Retries* below:

```bash
curl -XPOST http://127.0.0.1:5000/event -H 'Content-Type: application/json' \
  -d '{"type": "withdraw", "amount": "150.00", "user_id": 1, "time": 5, "event_id": "abc-123"}'
```

## Design Overview

The service is deliberately small — six modules, no framework magic:

- **`models.py`** — Pydantic request/response schemas. All input validation happens here, declaratively: the schema *is* the validation answer.
- **`state.py`** — in-memory per-user state: streak counters, a rolling window of recent deposits with a running total, the last event time and recently seen event ids. All mutation lives here and nowhere else.
- **`rules.py`** — pure functions, `(event, state) -> alert code | None`. Rules never mutate state, which makes each independently unit-testable.
- **`constants.py`** — event types, every threshold, input and memory limit, and alert code, with the interpretation decisions documented beside them.
- **`log.py`** — JSON log formatting.
- **`main.py`** — glue only: parse, de-duplicate, observe, evaluate, log, respond.

The `/event` flow is: Pydantic parses and validates → a repeated `event_id` returns its earlier response → `UserState.observe()` checks ordering and the window cap, then updates the user's state → every rule is evaluated against post-update state → fired codes are logged and returned. One event may legitimately trigger multiple codes.

## Key Decisions

**Money is `Decimal`, end to end.** The brief sends `amount` as a string; parsing to `Decimal` rather than `float` avoids binary floating-point drift when summing deposits across the 30-second window.

**In-memory persistence, no database.** The brief leaves persistence open. Because `time` always increases, state is a compact summary (streaks + a small window), not full history. For a single-process service this is the simplest thing that works; the trade-off — state lost on restart, no horizontal scaling — is acceptable because both fixes (event sourcing, a shared store) are additive, and the mutation surface is isolated behind `StateStore`.

**Per-user isolation.** All state is keyed by `user_id`. Events from different users interleave freely without affecting each other's streaks, windows or clocks.

**Bounded memory.** Three caps keep a long-running process from growing without limit, each chosen far above legitimate use:
- At most 100,000 users are held; beyond that the least recently active user is evicted. Their streaks and window are lost, so their next event starts fresh — a small loss of alert recall traded for bounded memory.
- At most 1,000 deposits per user inside one 30-second window; a further deposit gets 429 and is not recorded. Code 123 fires long before this.
- At most 1,000 remembered event ids per user (see *Retries*).

**Retries.** The brief's payload has no id, so a client that retries after a timeout would have its event counted twice — enough to fire code 30 falsely. An optional `event_id` fixes this: if the user has sent that id among their last 1,000 events, the original response is returned and nothing changes. Requests without an id behave exactly as before. A reused id with a *different* payload is still treated as a retry; clients must not reuse ids.

**Concurrency.** The handler is `async def` and does only in-memory CPU work with no `await`, so all store access happens on the event-loop thread and no lock is needed. If handlers were `def`, FastAPI would run them in a threadpool and the store would need a `threading.Lock`.

**Error handling.** Malformed input — unparseable JSON or schema violations — gets FastAPI's single 422 shape with field-level detail. An event that is valid on its own but earlier than the user's previous event gets 409 Conflict, since it clashes with stored state rather than being malformed. A deposit beyond the window cap gets 429. Rejected events never change state.

**Alerts are logged as JSON.** Each alerting event is logged at WARNING as one JSON object (user_id, time, type, amount, codes), so alerts are recorded server-side and indexable, not only returned in the HTTP response. Amounts are included deliberately: an alert can't be investigated without them, and no personal details are logged.

**Testing.** Example tests pin each documented interpretation at its boundary. A Hypothesis property test then checks every response against a brute-force reference that re-scans the user's full history, over generated streams biased towards boundary amounts and times. It was confirmed to catch off-by-one mutations in every rule.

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
   - `time` must be non-negative, and must not be earlier than the user's previous event (409). The brief says time always increases, so this should never fire for a well-behaved client, but window pruning silently gives wrong totals if it does happen. Equal times are allowed.
8. **Multiple alert codes on one event.** A single event can trigger several rules; all codes are returned in a fixed order (1100, 30, 300, 123), which matches the brief's `[300, 123]` example.

## Limitations and What I'd Change Next

- Restart clears all state. The fix is replaying the event stream, which the derive-state-from-events design already permits.
- Single process only. Scaling out would need a shared store or sticky routing by `user_id`.
- Ordering is enforced per user, not globally, which is all the rules need.
- The memory caps are constants, not configuration.

## Challenges Encountered

The four rules are individually simple; the difficulty was in the spec's ambiguities (streak resets, window boundaries, withdrawal interactions) and in deciding, for each failing test, whether the *code* or the *test* was wrong. The most instructive moments:

- **Order-dependent test failures from shared state.** Tests passed alone but failed together. The route took its store from a dependency that returned a module-level singleton, overriding the fresh store each test passed to the app factory. Having the route close over the factory's store fixed it.
- **Two bugs that looked like one.** A test expecting `[300, 123]` returned `[300]`: the streak update compared each deposit with itself, *and* the enum values for 300 and 123 were swapped. Fixing either alone still gave a plausible-looking partial failure.
- **Tests drifting from documented decisions.** Two of my own tests contradicted interpretations the suite had already pinned. Fixing them by re-reading the decision log, not by nudging assertions to match output, made the suite stronger.

The lesson: boundary tests that pin each documented interpretation turn "some tests fail" into a precise diff against a decision log. Several bugs were caught only by assertions on *exact* alert-code lists.

## Use of AI Tools

- **Proton Lumo** — scaffolding the module structure, drafting initial versions of the models, state, rules and tests, and discussing the ambiguity trade-offs (rolling vs reset-on-fire, the closed window boundary, Decimal everywhere).
- **Claude Code** — expanding the test suite, then reviewing the finished solution against the brief and implementing the review's fixes: amount bounds (found an overflow that returned 500), per-user time ordering, a running window total, retry de-duplication, memory caps, lint cleanup, test reorganisation, JSON alert logging, a health endpoint, the property test, mypy, CI and these README updates.

I specified the design decisions, reviewed all generated code and debugged the failures described above. All code was read and understood before submission; the test suite is the evidence that behaviour matches the documented decisions.
