"""Property test: the incremental engine agrees with a naive reference.

The engine keeps compact state (streak counters, a pruned window with a
running total). The reference below instead re-scans each user's full
history on every event, written straight from the README's documented
interpretations. Hypothesis generates interleaved event streams for a
few users and checks every response matches.
"""

from decimal import Decimal

from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st

from alerting.main import create_app
from alerting.state import StateStore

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
    client = TestClient(create_app(StateStore()))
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
