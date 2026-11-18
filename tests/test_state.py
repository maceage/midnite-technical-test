import logging
from dataclasses import FrozenInstanceError
from decimal import Decimal

import pytest

from alerting.config import Settings
from alerting.constants import (
    MAX_REMEMBERED_EVENT_IDS,
    MAX_WINDOW_DEPOSITS,
    AlertCode,
    EventType,
)
from alerting.state import (
    OutOfOrderEventError,
    RememberedEvent,
    StateStore,
    UserState,
    WindowDeposit,
    WindowFullError,
)


def _window_times(state: UserState) -> list[int]:
    return [d.time for d in state.deposit_window]


class TestFreshState:
    """A new UserState holds nothing and has no streaks."""

    def test_defaults(self):
        state = UserState()
        assert list(state.deposit_window) == []
        assert state.window_total == 0
        assert state.last_deposit_amount is None
        assert state.deposit_streak == 0
        assert state.withdrawal_streak == 0

    def test_windows_are_not_shared_between_instances(self):
        """Guards the default_factory: a shared deque would leak deposits."""
        a, b = UserState(), UserState()
        a.observe_deposit(time=0, amount=Decimal("10.00"))
        assert list(b.deposit_window) == []


class TestObserveWithdrawal:
    """Withdrawals only advance the withdrawal streak."""

    def test_increments_withdrawal_streak(self):
        state = UserState()
        state.observe_withdrawal()
        state.observe_withdrawal()
        assert state.withdrawal_streak == 2

    def test_leaves_deposit_tracking_untouched(self):
        state = UserState()
        state.observe_deposit(time=0, amount=Decimal("10.00"))
        state.observe_deposit(time=1, amount=Decimal("20.00"))
        state.observe_withdrawal()
        assert state.deposit_streak == 2
        assert state.last_deposit_amount == Decimal("20.00")
        assert _window_times(state) == [0, 1]

    def test_does_not_prune_the_window(self):
        """Pruning is lazy: only a deposit triggers it."""
        state = UserState()
        state.observe_deposit(time=0, amount=Decimal("10.00"))
        state.observe_withdrawal()
        assert _window_times(state) == [0]


class TestObserveDeposit:
    """Deposits feed the window, the increasing streak, and reset
    the withdrawal streak."""

    def test_appends_to_window(self):
        state = UserState()
        state.observe_deposit(time=5, amount=Decimal("10.00"))
        assert list(state.deposit_window) == [
            WindowDeposit(time=5, amount=Decimal("10.00"))
        ]

    def test_resets_withdrawal_streak(self):
        state = UserState()
        state.observe_withdrawal()
        state.observe_withdrawal()
        state.observe_deposit(time=0, amount=Decimal("10.00"))
        assert state.withdrawal_streak == 0

    def test_records_last_deposit_amount(self):
        state = UserState()
        state.observe_deposit(time=0, amount=Decimal("10.00"))
        state.observe_deposit(time=1, amount=Decimal("5.00"))
        assert state.last_deposit_amount == Decimal("5.00")

    def test_first_deposit_starts_streak_at_one(self):
        state = UserState()
        state.observe_deposit(time=0, amount=Decimal("10.00"))
        assert state.deposit_streak == 1

    def test_strictly_larger_deposit_extends_streak(self):
        state = UserState()
        for t, amount in enumerate(["10.00", "10.01", "50.00"]):
            state.observe_deposit(time=t, amount=Decimal(amount))
        assert state.deposit_streak == 3

    @pytest.mark.parametrize("second", ["10.00", "9.99"])
    def test_non_increasing_deposit_restarts_streak_at_one(self, second):
        state = UserState()
        state.observe_deposit(time=0, amount=Decimal("5.00"))
        state.observe_deposit(time=1, amount=Decimal("10.00"))
        state.observe_deposit(time=2, amount=Decimal(second))
        assert state.deposit_streak == 1

    def test_adds_to_running_total(self):
        state = UserState()
        state.observe_deposit(time=0, amount=Decimal("10.00"))
        state.observe_deposit(time=1, amount=Decimal("0.01"))
        assert state.window_total == Decimal("10.01")

    def test_prunes_before_appending(self):
        state = UserState()
        state.observe_deposit(time=0, amount=Decimal("10.00"))
        state.observe_deposit(time=31, amount=Decimal("10.00"))
        assert _window_times(state) == [31]


class TestObserve:
    """observe() dispatches on event type."""

    def test_withdraw_event_advances_withdrawal_streak(self):
        state = UserState()
        state.observe(EventType.WITHDRAW, time=0, amount=Decimal("1"))
        assert state.withdrawal_streak == 1
        assert list(state.deposit_window) == []

    def test_deposit_event_feeds_window(self):
        state = UserState()
        state.observe(EventType.DEPOSIT, time=3, amount=Decimal("5"))
        assert _window_times(state) == [3]
        assert state.deposit_streak == 1


class TestEventOrdering:
    """observe() rejects events earlier than the previous one."""

    @staticmethod
    def _observe(state: UserState, type_: str, time: int) -> None:
        state.observe(EventType(type_), time=time, amount=Decimal("1"))

    def test_earlier_event_is_rejected(self):
        state = UserState()
        self._observe(state, "deposit", 10)
        with pytest.raises(OutOfOrderEventError):
            self._observe(state, "withdraw", 9)

    def test_rejected_event_leaves_state_untouched(self):
        state = UserState()
        self._observe(state, "deposit", 10)
        before = repr(state)
        with pytest.raises(OutOfOrderEventError):
            self._observe(state, "deposit", 5)
        assert repr(state) == before

    def test_equal_time_is_allowed(self):
        state = UserState()
        self._observe(state, "deposit", 10)
        self._observe(state, "deposit", 10)
        assert _window_times(state) == [10, 10]


class TestWindowCap:
    """observe() refuses deposits beyond MAX_WINDOW_DEPOSITS."""

    @staticmethod
    def _fill(state: UserState, time: int = 0) -> None:
        for _ in range(MAX_WINDOW_DEPOSITS):
            state.observe(EventType.DEPOSIT, time=time, amount=Decimal("1"))

    def test_deposit_beyond_cap_is_rejected_unrecorded(self):
        state = UserState()
        self._fill(state)
        before = repr(state)
        with pytest.raises(WindowFullError):
            state.observe(EventType.DEPOSIT, time=0, amount=Decimal("1"))
        assert repr(state) == before

    def test_withdrawals_are_unaffected(self):
        state = UserState()
        self._fill(state)
        state.observe(EventType.WITHDRAW, time=0, amount=Decimal("1"))
        assert state.withdrawal_streak == 1

    def test_room_returns_once_deposits_age_out(self):
        state = UserState()
        self._fill(state)
        state.observe(EventType.DEPOSIT, time=31, amount=Decimal("1"))
        assert _window_times(state) == [31]


def _remembered(*codes: AlertCode) -> RememberedEvent:
    return RememberedEvent(EventType.WITHDRAW, 0, Decimal("150.00"), codes)


class TestRecentEvents:
    """Remembered event_ids for retry de-duplication."""

    def test_unseen_id_returns_none(self):
        assert UserState().recall("a") is None

    def test_remembers_event(self):
        state = UserState()
        state.remember("a", _remembered(AlertCode.LARGE_WITHDRAWAL))
        assert state.recall("a") == _remembered(AlertCode.LARGE_WITHDRAWAL)

    def test_forgets_oldest_beyond_limit(self):
        state = UserState()
        for i in range(MAX_REMEMBERED_EVENT_IDS + 1):
            state.remember(str(i), _remembered())
        assert state.recall("0") is None
        assert state.recall("1") == _remembered()
        assert len(state.recent_events) == MAX_REMEMBERED_EVENT_IDS

    def test_matches_compares_payload_by_value(self):
        event = _remembered()
        assert event.matches(EventType.WITHDRAW, 0, Decimal("150.0"))
        assert not event.matches(EventType.DEPOSIT, 0, Decimal("150.00"))
        assert not event.matches(EventType.WITHDRAW, 1, Decimal("150.00"))
        assert not event.matches(EventType.WITHDRAW, 0, Decimal("150.01"))


class TestPruneWindow:
    """The window is the closed interval [now - 30, now]."""

    @staticmethod
    def _state_with(*times: int) -> UserState:
        state = UserState()
        state.deposit_window.extend(
            WindowDeposit(time=t, amount=Decimal("1.00")) for t in times
        )
        state.window_total = Decimal(len(times))
        return state

    def test_keeps_deposit_exactly_30_seconds_old(self):
        state = self._state_with(0)
        state.prune_window(now=30)
        assert _window_times(state) == [0]

    def test_drops_deposit_31_seconds_old(self):
        state = self._state_with(0)
        state.prune_window(now=31)
        assert _window_times(state) == []

    def test_drops_only_expired_prefix(self):
        state = self._state_with(0, 5, 10, 40)
        state.prune_window(now=40)
        assert _window_times(state) == [10, 40]

    def test_pruning_subtracts_from_running_total(self):
        state = self._state_with(0, 5, 10, 40)
        state.prune_window(now=40)
        assert state.window_total == Decimal("2")

    def test_empty_window_is_a_no_op(self):
        state = UserState()
        state.prune_window(now=1_000)
        assert _window_times(state) == []

    def test_does_not_touch_streaks(self):
        state = self._state_with(0)
        state.deposit_streak = 2
        state.withdrawal_streak = 1
        state.prune_window(now=100)
        assert (state.deposit_streak, state.withdrawal_streak) == (2, 1)


class TestWindowDeposit:

    def test_is_immutable(self):
        deposit = WindowDeposit(time=0, amount=Decimal("10.00"))
        with pytest.raises(FrozenInstanceError):
            deposit.amount = Decimal("999.00")


class TestStateStore:
    """Per-user state lookup."""

    def test_creates_fresh_state_for_unknown_user(self):
        state = StateStore().get_or_create(1)
        assert state == UserState()

    def test_returns_same_instance_for_same_user(self):
        store = StateStore()
        assert store.get_or_create(1) is store.get_or_create(1)

    def test_users_get_independent_state(self):
        store = StateStore()
        store.get_or_create(1).observe_withdrawal()
        assert store.get_or_create(2).withdrawal_streak == 0

    def test_mutations_persist_between_lookups(self):
        store = StateStore()
        store.get_or_create(1).observe_deposit(time=0, amount=Decimal("10.00"))
        assert store.get_or_create(1).last_deposit_amount == Decimal("10.00")

    def test_evicts_least_recently_active_user_beyond_limit(self):
        store = StateStore(Settings(max_tracked_users=2))
        store.get_or_create(1).observe_withdrawal()
        store.get_or_create(2).observe_withdrawal()
        store.get_or_create(1)                     # user 1 now most recent
        store.get_or_create(3)                     # evicts user 2
        assert len(store) == 2
        assert store.get_or_create(1).withdrawal_streak == 1
        assert store.get_or_create(2).withdrawal_streak == 0  # fresh

    def test_eviction_is_logged(self, caplog):
        store = StateStore(Settings(max_tracked_users=1))
        store.get_or_create(1)
        with caplog.at_level(logging.INFO, logger="alerting.state"):
            store.get_or_create(2)
        [record] = caplog.records
        assert record.getMessage() == "user evicted"
        assert record.fields == {"user_id": 1, "reason": "max_tracked_users"}

    def test_new_users_get_the_configured_caps(self):
        settings = Settings(max_window_deposits=2, max_remembered_event_ids=3)
        state = StateStore(settings).get_or_create(1)
        assert (state.max_window_deposits, state.max_remembered_event_ids) == (2, 3)

    def test_stores_are_independent(self):
        """Each app instance gets its own store; tests rely on this."""
        a, b = StateStore(), StateStore()
        a.get_or_create(1).observe_withdrawal()
        assert b.get_or_create(1).withdrawal_streak == 0


class TestStoredItemBudget:
    """The store-wide budget on deposits plus remembered event_ids."""

    @staticmethod
    def _store(budget: int) -> StateStore:
        return StateStore(Settings(
            max_window_deposits=2, max_remembered_event_ids=2,
            max_stored_items=budget,
        ))

    @staticmethod
    def _deposit(store: StateStore, user_id: int, time: int = 0) -> None:
        store.get_or_create(user_id).observe_deposit(time, Decimal("1"))
        store.account(user_id)

    def test_counts_items_across_users(self):
        store = self._store(10)
        self._deposit(store, 1)
        self._deposit(store, 1)
        self._deposit(store, 2)
        store.get_or_create(2).remember("a", _remembered())
        store.account(2)
        assert store.stored_items == 4

    def test_pruning_is_credited_back(self):
        store = self._store(10)
        self._deposit(store, 1, time=0)
        self._deposit(store, 1, time=0)
        self._deposit(store, 1, time=31)   # prunes both earlier deposits
        assert store.stored_items == 1

    def test_evicts_least_recently_active_until_within_budget(self, caplog):
        store = self._store(4)
        for user_id in (1, 2):
            self._deposit(store, user_id)
            self._deposit(store, user_id)
        with caplog.at_level(logging.INFO, logger="alerting.state"):
            self._deposit(store, 3)          # 5 items > 4: evict user 1
        assert store.stored_items == 3
        assert len(store) == 2
        assert store.get_or_create(1).stored_items == 0   # fresh
        assert caplog.records[0].fields == {
            "user_id": 1, "reason": "max_stored_items",
        }

    def test_never_evicts_the_current_user(self):
        store = self._store(4)
        self._deposit(store, 1)
        self._deposit(store, 1)
        state = store.get_or_create(1)
        state.remember("a", _remembered())
        state.remember("b", _remembered())
        store.account(1)
        assert store.stored_items == 4
        assert len(store) == 1


class TestSettingsValidation:

    def test_budget_must_fit_one_user_at_caps(self):
        with pytest.raises(ValueError, match="max_stored_items"):
            Settings(max_window_deposits=5, max_remembered_event_ids=5,
                     max_stored_items=9)
