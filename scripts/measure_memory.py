"""Measure the store's memory at its default limits (worst case).

Fills a StateStore to every default limit at once: max_tracked_users
users, with max_stored_items items held by as few users as their caps
allow, every item at its largest (12-digit amounts, 64-character
event_ids). Prints the traced allocation, which is what the README's
memory figure quotes.

    uv run python scripts/measure_memory.py
"""

import tracemalloc
from decimal import Decimal

from alerting.config import Settings
from alerting.constants import AlertCode, EventType
from alerting.state import RememberedEvent, StateStore


def main() -> None:
    settings = Settings()
    per_user = settings.max_window_deposits + settings.max_remembered_event_ids
    full_users = settings.max_stored_items // per_user

    tracemalloc.start()
    store = StateStore(settings)
    for user_id in range(1, settings.max_tracked_users + 1):
        state = store.get_or_create(user_id)
        if user_id <= full_users:
            for i in range(settings.max_window_deposits):
                amount = Decimal(f"9999999{user_id % 1000:03d}.{i % 100:02d}")
                state.observe_deposit(time=0, amount=amount)
            for i in range(settings.max_remembered_event_ids):
                state.remember(
                    f"{user_id:032d}{i:032d}",
                    RememberedEvent(
                        EventType.WITHDRAW, 0, Decimal("9999999999.99"),
                        (AlertCode.LARGE_WITHDRAWAL,
                         AlertCode.THREE_CONSECUTIVE_WITHDRAWALS),
                    ),
                )
        store.account(user_id)
    current, _ = tracemalloc.get_traced_memory()

    assert len(store) == settings.max_tracked_users
    assert store.stored_items == settings.max_stored_items
    print(f"users:        {len(store):,}")
    print(f"stored items: {store.stored_items:,}")
    print(f"traced:       {current / 2**20:,.0f} MiB")


if __name__ == "__main__":
    main()
