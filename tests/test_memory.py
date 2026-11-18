"""Regression guard for the documented worst-case memory (~400 MiB).

scripts/measure_memory.py fills every default limit, which takes too
long for the suite. This measures the same per-user and per-item costs
on a sample and extrapolates to the default limits, failing if a change
(e.g. a new field on UserState or RememberedEvent) pushes the worst case
past the headroom over the documented figure.
"""

import tracemalloc
from decimal import Decimal

from alerting.config import Settings
from alerting.constants import AlertCode, EventType
from alerting.state import RememberedEvent, StateStore

#: Documented figure is 401 MiB; allow ~12% headroom before failing.
WORST_CASE_LIMIT_MIB = 450
SAMPLE_USERS = 2000


def test_worst_case_memory_stays_within_documented_bound():
    settings = Settings()
    tracemalloc.start()
    try:
        store = StateStore(settings)
        before_users = tracemalloc.get_traced_memory()[0]
        for user_id in range(1, SAMPLE_USERS + 1):
            store.get_or_create(user_id)
            store.account(user_id)
        before_items = tracemalloc.get_traced_memory()[0]

        state = store.get_or_create(1)
        for i in range(settings.max_window_deposits):
            state.observe_deposit(0, Decimal(f"9999999{i % 1000:03d}.{i % 100:02d}"))
        for i in range(settings.max_remembered_event_ids):
            state.remember(f"{i:064d}", RememberedEvent(
                EventType.WITHDRAW, 0, Decimal("9999999999.99"),
                (AlertCode.LARGE_WITHDRAWAL, AlertCode.THREE_CONSECUTIVE_WITHDRAWALS),
            ))
        store.account(1)
        after = tracemalloc.get_traced_memory()[0]
    finally:
        tracemalloc.stop()

    items = settings.max_window_deposits + settings.max_remembered_event_ids
    per_user = (before_items - before_users) / SAMPLE_USERS
    per_item = (after - before_items) / items
    worst_case_mib = (
        per_user * settings.max_tracked_users + per_item * settings.max_stored_items
    ) / 2**20

    assert worst_case_mib < WORST_CASE_LIMIT_MIB, (
        f"worst case ~{worst_case_mib:.0f} MiB ({per_user:.0f} B/user, "
        f"{per_item:.0f} B/item); re-measure with scripts/measure_memory.py "
        "and update the README if this is intended"
    )
