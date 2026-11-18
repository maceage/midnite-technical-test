"""Property test: the incremental engine agrees with a naive reference.

The engine keeps compact state (streak counters, a pruned window with a
running total). The reference below instead re-scans each user's full
history on every event, written straight from the README's documented
interpretations. Hypothesis generates interleaved event streams for a
few users and checks every response matches.

A second test adds the operational paths to the stream — retries by
event_id, changed retries, out-of-order times and the window cap — and
checks status codes against a reference model of those rules too.
"""

from collections import OrderedDict
from dataclasses import dataclass, field
from decimal import Decimal

from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st

from alerting.config import Settings
from alerting.main import create_app

History = list[tuple[str, Decimal, int]]


def reference_codes(history: History) -> list[int]:
    """Codes for the last event in `history`, by brute force."""
    type_, amount, time = history[-1]
    deposits = [e for e in history if e[0] == "deposit"]
    codes = []
    if type_ == "withdraw" and amount > 100:
        codes.append(1100)
    if (
        type_ == "withdraw"
        and len(history) >= 3
        and all(e[0] == "withdraw" for e in history[-3:])
    ):
        codes.append(30)
    if (
        type_ == "deposit"
        and len(deposits) >= 3
        and deposits[-3][1] < deposits[-2][1] < deposits[-1][1]
    ):
        codes.append(300)
    if type_ == "deposit" and sum(a for _, a, t in deposits if t >= time - 30) > 200:
        codes.append(123)
    return codes


# Random values rarely land exactly on a threshold, so mix in the
# boundary amounts and time steps the documented decisions hinge on.
amounts = st.one_of(
    st.sampled_from(["50.00", "99.99", "100.00", "100.01", "150.00", "200.00"]).map(
        Decimal
    ),
    st.integers(min_value=1, max_value=25_000).map(lambda c: Decimal(c) / 100),
)
time_steps = st.one_of(
    st.sampled_from([0, 1, 15, 29, 30, 31]),
    st.integers(min_value=0, max_value=40),
)

events = st.lists(
    st.tuples(
        st.sampled_from(["deposit", "withdraw"]),
        amounts,
        st.integers(min_value=1, max_value=2),        # user_id
        time_steps,
    ),
    max_size=40,
)


@settings(max_examples=200, deadline=None)
@given(events)
def test_engine_matches_reference(stream):
    client = TestClient(create_app())
    histories: dict[int, History] = {}
    time = 0
    for type_, amount, user_id, step in stream:
        time += step  # globally non-decreasing, as the brief guarantees
        history = histories.setdefault(user_id, [])
        history.append((type_, amount, time))

        r = client.post("/event", json={
            "type": type_, "amount": str(amount), "user_id": user_id, "time": time,
        })

        assert r.status_code == 200
        assert r.json()["alert_codes"] == reference_codes(history), history


WINDOW_CAP = 2
REMEMBERED_IDS = 2

Payload = tuple[str, Decimal, int]


@dataclass
class ReferenceUser:
    history: History = field(default_factory=list)
    last_time: int | None = None
    #: Every event_id ever sent for this user, with its payload, so a
    #: retry can target an id the engine has already forgotten.
    issued: dict[str, Payload] = field(default_factory=dict)
    remembered: OrderedDict[str, list[int]] = field(default_factory=OrderedDict)


ops = st.lists(
    st.tuples(
        st.sampled_from(["plain", "new_id", "retry", "retry_changed"]),
        st.sampled_from(["deposit", "withdraw"]),
        amounts,
        st.integers(min_value=1, max_value=2),        # user_id
        st.one_of(time_steps, st.sampled_from([-1, -10])),  # may go backwards
        st.integers(min_value=0, max_value=3),        # which earlier id to retry
    ),
    max_size=40,
)


def _expect_new_event(
    user: ReferenceUser, event_id: str | None, payload: Payload
) -> tuple[int, object]:
    """Expected outcome of an event the engine hasn't seen (or forgot)."""
    type_, amount, time = payload
    in_window = sum(
        1 for t_, _, t in user.history if t_ == "deposit" and t >= time - 30
    )
    if user.last_time is not None and time < user.last_time:
        return 409, "out_of_order"
    if type_ == "deposit" and in_window >= WINDOW_CAP:
        return 429, "window_full"
    user.history.append(payload)
    user.last_time = time
    codes = reference_codes(user.history)
    if event_id is not None:
        user.remembered[event_id] = codes
        if len(user.remembered) > REMEMBERED_IDS:
            user.remembered.popitem(last=False)
    return 200, codes


@settings(max_examples=300, deadline=None)
@given(ops)
def test_operational_paths_match_reference(stream):
    client = TestClient(create_app(Settings(
        max_window_deposits=WINDOW_CAP, max_remembered_event_ids=REMEMBERED_IDS,
    )))
    users: dict[int, ReferenceUser] = {}
    clock = 0
    next_id = 0
    for kind, type_, amount, user_id, step, pick in stream:
        time = max(0, clock + step)
        clock = max(clock, time)
        user = users.setdefault(user_id, ReferenceUser())
        payload: Payload = (type_, amount, time)
        event_id = None

        if kind.startswith("retry") and user.issued:
            ids = list(user.issued)
            event_id = ids[-1 - pick % len(ids)]
            payload = user.issued[event_id]
            if kind == "retry_changed":
                payload = (payload[0], payload[1] + Decimal("0.01"), payload[2])
            if event_id in user.remembered:
                if kind == "retry_changed":
                    expected: tuple[int, object] = (409, "event_id_reused")
                else:
                    expected = (200, user.remembered[event_id])
            else:
                # Forgotten (or never accepted): the engine sees a new event.
                expected = _expect_new_event(user, event_id, payload)
        else:
            if kind != "plain":
                event_id, next_id = f"e{next_id}", next_id + 1
                user.issued[event_id] = payload
            expected = _expect_new_event(user, event_id, payload)

        type_, amount, time = payload
        body = {"type": type_, "amount": str(amount), "user_id": user_id, "time": time}
        if event_id is not None:
            body["event_id"] = event_id
        r = client.post("/event", json=body)

        status, result = expected
        assert r.status_code == status, (body, r.json())
        if status == 200:
            assert r.json()["alert_codes"] == result, (body, user.history)
        else:
            assert r.json()["detail"][0]["type"] == result
