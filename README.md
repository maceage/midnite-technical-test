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
brief's payload, so the brief's curl example behaves as specified. How to
run and configure them is in [docs/OPERATIONS.md](docs/OPERATIONS.md).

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

Interactive API docs are at `http://127.0.0.1:5000/docs`. CI
(`.github/workflows/ci.yml`) runs ruff, mypy and pytest on Python 3.12 and
3.15, on Linux and Windows.

`python -m alerting` is the supported way to start the service, and it
must run as a **single process on one host** — state lives in memory.
See [docs/OPERATIONS.md](docs/OPERATIONS.md) for why, and for
configuration, retries, error responses, memory limits and metrics.

## Design Overview

- **`models.py`** — Pydantic request/response schemas. All input validation happens here, declaratively.
- **`state.py`** — in-memory per-user state: streak counters and a rolling deposit window with a running total (plus, for the extras, the last event time, recent event ids, and the store's memory limits). All mutation lives here.
- **`rules.py`** — pure functions, `(event, state) -> alert code | None`. Rules never mutate state, so each is independently unit-testable.
- **`constants.py`** — rule thresholds and alert codes, with interpretation decisions documented beside them.
- **`main.py`** — the endpoint: parse, observe, evaluate, respond, plus retries, error mapping, auth, logging and metrics.

The extras live in `config.py`, `lock.py`, `log.py`, `metrics.py` and `__main__.py`.

The `/event` flow: Pydantic validates → `UserState.observe()` updates the user's state → every rule is evaluated against post-update state → fired codes are returned. One event may trigger several codes.

## Key Decisions

**Money is `Decimal`, end to end.** The brief sends `amount` as a string; `Decimal` rather than `float` avoids binary floating-point drift when summing deposits across the window.

**In-memory persistence, no database.** The brief leaves persistence open. Because `time` always increases, state is a compact summary (streaks + a small window), not full history. For a single-process service this is the simplest thing that works; the trade-off — state lost on restart, no horizontal scaling — is acceptable because both fixes (event sourcing, a shared store) are additive, and all mutation is isolated behind `StateStore`.

**Per-user isolation.** All state is keyed by `user_id`. Events from different users interleave freely without affecting each other's streaks, windows or clocks.

**Concurrency.** The handler is `async def` and does only in-memory CPU work with no `await`, so all store access happens on the event-loop thread and no lock is needed. If handlers were `def`, FastAPI would run them in a threadpool and the store would need a `threading.Lock`.

**Production extras.** Retries by `event_id`, per-user ordering, memory limits, authentication, the single-process lock, a common error format, JSON logs and metrics are described in [docs/OPERATIONS.md](docs/OPERATIONS.md).

**Testing.** Example tests pin each documented interpretation at its boundary. Two Hypothesis property tests check every response against a brute-force reference model that re-scans full history: one for the four rules, and one that also mixes in retries, changed retries, backwards times and the window cap. Both were confirmed to catch deliberate off-by-one changes in every rule and limit. A memory test guards the documented worst case.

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
- One process on one host only. The lock stops extra workers on a host but can't see other replicas or containers, which would silently split state. Scaling out would need a shared store or sticky routing by `user_id`.
- Only `python -m alerting` enforces the API-key check for public addresses; starting uvicorn directly bypasses it.
- Ordering is enforced per user, not globally, which is all the rules need.
- A single shared API key; per-client keys or mTLS would be the next step.

## Challenges Encountered

The four rules are individually simple; the difficulty was in the spec's ambiguities (streak resets, window boundaries, withdrawal interactions) and in deciding, for each failing test, whether the *code* or the *test* was wrong. The most instructive moments:

- **Order-dependent test failures from shared state.** Tests passed alone but failed together. The route took its store from a dependency that returned a module-level singleton, overriding the fresh store each test passed to the app factory. Having the route close over the factory's store fixed it.
- **Two bugs that looked like one.** A test expecting `[300, 123]` returned `[300]`: the streak update compared each deposit with itself, *and* the enum values for 300 and 123 were swapped. Fixing either alone still gave a plausible-looking partial failure.
- **Tests drifting from documented decisions.** Two of my own tests contradicted interpretations the suite had already pinned. Fixing them by re-reading the decision log, not by nudging assertions to match output, made the suite stronger.
- **Property tests that passed too easily.** The first property tests passed even with deliberate bugs in them, because random inputs rarely hit the exact boundaries or retried a forgotten id. Biasing the generators towards boundary values and older ids fixed that; checking that a test *fails* on a known bug proved as important as checking it passes.

The lesson: boundary tests that pin each documented interpretation turn "some tests fail" into a precise diff against a decision log. Several bugs were caught only by assertions on *exact* alert-code lists.

## Use of AI Tools

- **Proton Lumo** — scaffolding the module structure, drafting initial versions of the models, state, rules and tests, and discussing the ambiguity trade-offs (rolling vs reset-on-fire, the closed window boundary, Decimal everywhere).
- **Claude Code** — first expanded the test suite. Then, over several rounds in which I asked it to review the solution and fix what it found, it wrote most of the code beyond the four rules: amount bounds (it found an overflow that returned 500), per-user time ordering, the running window total, `event_id` retries, memory limits and their measurement, the optional API key and safer defaults, the single-process lock, the common error format, JSON logging, metrics, the health endpoint, configuration, the property and memory tests, strict mypy, CI, `docs/OPERATIONS.md`, and most of this README's current wording.

I specified the original design and the interpretations under *Assumptions and Ambiguity Calls*, and debugged the failures described under *Challenges Encountered*. The production extras were added at my request in those review rounds; the test suite and the operations guide document their intended behaviour.
