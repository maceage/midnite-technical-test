from decimal import Decimal

from alerting.constants import AlertCode
from alerting.models import Event
from alerting.rules import (
    evaluate,
    rule_consecutive_increasing_deposits,
    rule_consecutive_withdrawals,
    rule_high_deposit_total_in_window,
    rule_large_withdrawal,
)
from alerting.state import UserState


def _event(type_: str = "deposit", amount: str = "10.00", time: int = 0) -> Event:
    return Event(type=type_, amount=Decimal(amount), user_id=1, time=time)


class TestRuleFunctions:
    """Rules called directly, without the HTTP layer.

    The README promises rules are pure (Event, UserState) -> code | None
    functions; these tests hold them to that.
    """

    def test_fresh_state_fires_nothing(self):
        assert evaluate(_event(), UserState()) == []

    def test_large_withdrawal_ignores_state(self):
        event = _event("withdraw", "100.01")
        assert rule_large_withdrawal(event, UserState()) is AlertCode.LARGE_WITHDRAWAL

    def test_consecutive_withdrawals_reads_streak_threshold(self):
        event = _event("withdraw")
        below = UserState(withdrawal_streak=2)
        assert rule_consecutive_withdrawals(event, below) is None
        assert (
            rule_consecutive_withdrawals(event, UserState(withdrawal_streak=3))
            is AlertCode.THREE_CONSECUTIVE_WITHDRAWALS
        )

    def test_increasing_deposits_reads_streak_threshold(self):
        event = _event("deposit")
        below = UserState(deposit_streak=2)
        assert rule_consecutive_increasing_deposits(event, below) is None
        assert (
            rule_consecutive_increasing_deposits(event, UserState(deposit_streak=3))
            is AlertCode.CONSECUTIVE_INCREASING_DEPOSITS
        )

    def test_consecutive_withdrawals_never_fires_on_deposit(self):
        """Each rule checks its own event type rather than relying on a
        deposit having reset the streak."""
        state = UserState(withdrawal_streak=5)
        assert rule_consecutive_withdrawals(_event("deposit"), state) is None

    def test_increasing_deposits_never_fires_on_withdrawal(self):
        state = UserState(deposit_streak=5)
        assert rule_consecutive_increasing_deposits(_event("withdraw"), state) is None

    def test_window_total_sums_retained_deposits(self):
        state = UserState()
        state.observe_deposit(time=0, amount=Decimal("100.00"))
        state.observe_deposit(time=1, amount=Decimal("100.01"))
        assert (
            rule_high_deposit_total_in_window(_event(time=1), state)
            is AlertCode.HIGH_DEPOSITS_IN_WINDOW
        )

    def test_evaluate_does_not_mutate_state(self):
        state = UserState()
        state.observe_deposit(time=0, amount=Decimal("250"))
        state.withdrawal_streak = state.deposit_streak = 3
        before = (
            list(state.deposit_window),
            state.window_total,
            state.last_deposit_amount,
            state.deposit_streak,
            state.withdrawal_streak,
        )
        assert evaluate(_event("deposit", "250"), state) == [300, 123]
        evaluate(_event("withdraw", "150.00"), state)
        evaluate(_event("deposit", "50.00"), state)
        after = (
            list(state.deposit_window),
            state.window_total,
            state.last_deposit_amount,
            state.deposit_streak,
            state.withdrawal_streak,
        )
        assert after == before
