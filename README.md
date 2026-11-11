# Midnite Take-Home: Event Alerting API

A FastAPI service exposing `POST /event`, which ingests user actions
(deposits and withdrawals) and evaluates them against four alerting rules
aimed at detecting unusual account activity in a responsible-gaming context.

## How to Run

Requires Python 3.12+.

```bash
python -m venv .venv
source .venv/bin/activate        # .venv\Scripts\activate on Windows
pip install -e ".[dev]"
pytest                           # run the test suite
uvicorn alerting.main:app --port 5000
```

Then, using the example from the brief:

```bash
curl -XPOST http://127.0.0.1:5000/event -H 'Content-Type: application/json' \
  -d '{"type": "deposit", "amount": "42.00", "user_id": 1, "time": 0}'
```

Interactive API docs are available at `http://127.0.0.1:5000/docs`
(generated from the Pydantic models by FastAPI).

## Design Overview

The service is deliberately small — four modules, no framework magic:

- **`models.py`** — Pydantic request/response schemas. All input validation happens here, declaratively: the schema *is* the validation answer.
- **`state.py`** — in-memory per-user state: streak counters and a rolling window of recent deposits. All mutation lives here and nowhere else.
- **`rules.py`** — pure functions, `(event, state) -> alert code | None`. Rules never mutate state, which makes each independently unit-testable.
- **`constants.py`** — every threshold and alert code from the brief, with the interpretation decisions documented beside them.
- **`main.py`** — glue only: parse, mutate, evaluate, respond.

The `/event` flow is: Pydantic parses and validates → the relevant `observe_*` method updates the user's state → every rule is evaluated against post-update state → all fired codes are collected and returned. One event may legitimately trigger multiple codes.

## Key Decisions

**Money is `Decimal`, end to end.** The brief sends `amount` as a string; parsing to `Decimal` rather than `float` avoids binary floating-point drift when summing deposits across the 30-second window. In a payment-adjacent system that's a correctness bug waiting to happen, not a rounding quibble.

**In-memory persistence, no database.** The brief leaves persistence open. State is derived entirely from the event stream, and the assumption that `time` is atomically increasing means state is a compact summary (streaks + a small window), not full history. For a single-process, single-node endpoint this is the simplest thing that works; the trade-off — state lost on restart, no horizontal scaling — is acceptable because both fixes (event sourcing, a shared store) are additive, and the mutation surface is isolated behind `StateStore`, so swapping the backing store touches exactly one module.

**Per-user isolation.** All state is keyed by `user_id`. Events from different users interleave freely without affecting each other's streaks or windows; a test pins this explicitly.

**Concurrency.** The handler is `async def`, and the rule engine performs only in-memory CPU work with no `await` on shared resources — so all access to the store happens on the event-loop thread and no lock is required. If handlers were declared `def`, FastAPI would run them in a threadpool and the store would need a `threading.Lock`. The choice is made explicitly for this reason rather than by default.

**Error handling: one uniform 422 for malformed input.** Unparseable JSON bodies and schema violations both surface through FastAPI's validation machinery as a single consistent error shape (422 with field-level detail) rather than being split into 400 vs 422. That's FastAPI's default, kept deliberately — clients get one contract for all malformed input.

## Assumptions and Ambiguity Calls

The brief is intentionally open-ended; these are the interpretations I
made, each pinned by a named test:

1. **"Over 100" and "exceeds 200" are strict inequalities.** A withdrawal of exactly 100.00 does not alert (code 1100); a 30-second deposit total of exactly 200.00 does not alert (code 123).
2. **The 30-second window is the closed interval [t − 30, t].** Deposits exactly 30 seconds apart count toward the same window total. The boundary case is asserted in both directions (t = 30 stacks; t = 31 prunes).
3. **"3 consecutive withdrawals" uses rolling semantics.** Once three consecutive withdrawals exist, every further consecutive withdrawal re-fires code 30 until a deposit breaks the run. The alternative — reset on firing, one alert per incident — is equally defensible; rolling was chosen because it has no hidden reset branch and because, in a fraud/monitoring context, under-alerting is the costly failure mode. The same rolling logic applies to code 300.
4. **Withdrawals do not break the increasing-deposit streak (code 300).** The brief states withdrawals "can be ignored", so deposit, withdraw, deposit of increasing amounts counts as consecutive deposits. Streaks break only on a deposit that is not *strictly* larger than the previous one, and a non-increasing deposit restarts the run from itself — it counts as the first deposit of the new run, so only two further increases complete a new triple.
5. **Withdrawals do not reduce the 30-second deposit total.** The window tracks gross deposits only, since code 123 concerns deposit velocity, not net balance.
6. **Input validation is enforced, not just trusted.** `type` is restricted to the two literals the brief defines, amounts must be strictly positive, `user_id` strictly positive, `time` non-negative, and unknown fields are rejected (`extra="forbid"`). Invalid payloads receive 422s with field-level detail from Pydantic. One leniency: a numeric JSON `amount` is coerced to `Decimal` rather than rejected, since coercion is friendlier and lossless for this domain. The brief's guarantee that `time` is atomically increasing is assumed, not enforced — out-of-order events are undefined by the brief.
7. **Multiple alert codes on one event.** A single event can trigger several rules simultaneously; all codes are returned, in a fixed rule-evaluation order.

## Limitations and What I'd Change Next

- No eviction of inactive users — in a long-running process the per-user map would grow unboundedly. A periodic sweep (or last-seen timestamps checked on access) is the obvious fix; it felt out of scope here.
- Restart clears all state. Acceptable per the in-memory trade-off above; the fix is replaying the event stream, which the derive-state-from- events design already permits.
- Single process only. Scaling out would need a shared store or sticky routing by `user_id` — noted as a deliberate non-goal.

## Challenges Encountered

The four alert rules are individually simple; the difficulty lived in the spec's ambiguities (streak resets, window boundaries, withdrawal interactions) and in the debugging discipline of deciding, for each failing test, whether the *code* or the *test* was wrong. Notable moments:

- **Order-dependent test failures from shared state.** Tests passed individually but failed when the suite ran together. The cause was a variable-shadowing bug: the route declared `store` as a parameter filled by `Depends(get_store())`, which silently overrode the fresh store injected through the app factory, so every test client drained into a module-level singleton. Fixing the wiring (route closes over the factory's store parameter; dependency injection removed) made the per-test fixtures genuinely isolating.
- **Two interacting defects masked as one.** A test expecting
  `[300, 123]` returned `[300]`. Two bugs conspired: the streak update compared each deposit against itself (so rule 300 could never fire), and the enum values for 300 and 123 were transcribed swapped — the window rule was emitting the wrong code. Only fixing both produced the expected result; fixing either alone gave a plausible-looking partial failure.
- **Framework behaviour differing from assumed HTTP semantics.** I  expected unparseable JSON to return 400 and schema violations to return 422; FastAPI folds both into a single 422 validation pathway. Verified against the framework, test updated, decision documented above.
- **Test assertions drifting from documented decisions.** Two of my own tests contradicted choices the suite had already pinned: one asserted a withdrawal-code alert while inspecting the *deposit's* response (and used an amount below the strict threshold besides), and one miscounted streak semantics — treating a restarted run as needing three *additional* deposits rather than the restart counting as the first of a new triple. Resolving these by re-reading the documented interpretations (rather than nudging assertions to match output) strengthened the suite: three equal deposits is now a true discriminator for "strictly larger required."
- **Packaging.** A `src/`-layout package with `pip install -e .` needs an explicit build-backend mapping (`packages = ["src/alerting"]` in hatchling); autodetection guesses wrong without it. Also removed a  needless `from tests.conftest import *` line — pytest auto-discovers `conftest.py`, and the import both failed (no package) and was never required.

The overarching lesson from this build: boundary-focused tests that pin each documented interpretation turn "some tests fail" into a precise diff against a decision log, and make the code-vs-test judgment call tractable every time. Several bugs survived casual inspection and were caught only by assertions about *exact* expected alert-code lists.

## Use of AI Tools

I used Proton Lumo as an assistant during this exercise: for scaffolding module structure, drafting initial versions of the Pydantic models, state, rules, and test modules, and discussing the ambiguity trade-offs above (rolling re-fire vs reset-on-fire, the closed window boundary, and the Decimal-everywhere rule were all discussed with it). I specified the design decisions, reviewed and revised all generated code, and spent a substantial part of the effort debugging — adjudicating failing tests, diagnosing a variable-shadowing defect in the DI wiring, and correcting several test assertions that had drifted from the documented interpretations. The debugging was the most instructive part of the exercise. All code was read and understood before submission; the test suite is the proof that behaviour matches the documented decisions.