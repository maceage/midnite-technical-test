"""Pure rule evaluation for the /event endpoint.

Each rule is a function (Event, UserState) -> AlertCode | None.
Rules are pure: they read post-update state, never mutate it — all
mutation lives in state.py. The orchestrator runs every rule and
collects all fired codes, since one event may legitimately trigger
several (e.g. a deposit that completes an increasing triple while
also blowing the 30-second window total).

Comparison decisions (each has a boundary test):
- 1100 fires on amounts strictly greater than 100 ("over 100").
- 30 fires when the withdrawal streak reaches 3; it keeps firing
  on every subsequent withdrawal of the same run (streak > 2),
  which is the rolling reading of "3 consecutive withdrawals".
- 300 fires when the increasing-deposit streak reaches 3; likewise
  every subsequent increasing deposit re-fires it.
- 123 fires when the windowed total is strictly greater than 200
  ("exceeds"), counting the deposit that just arrived.
"""

from alerting.constants import (
    CONSECUTIVE_INCREASING_DEPOSIT_COUNT,
    CONSECUTIVE_WITHDRAWAL_COUNT,
    LARGE_WITHDRAWAL_THRESHOLD,
    WINDOW_DEPOSIT_TOTAL_THRESHOLD,
    AlertCode,
    EventType,
)
from alerting.models import Event
from alerting.state import UserState


def rule_large_withdrawal(event: Event, state: UserState) -> AlertCode | None:
    if event.type == EventType.WITHDRAW and event.amount > LARGE_WITHDRAWAL_THRESHOLD:
        return AlertCode.LARGE_WITHDRAWAL
    return None


def rule_consecutive_withdrawals(event: Event, state: UserState) -> AlertCode | None:
    if (
        event.type == EventType.WITHDRAW
        and state.withdrawal_streak >= CONSECUTIVE_WITHDRAWAL_COUNT
    ):
        return AlertCode.THREE_CONSECUTIVE_WITHDRAWALS
    return None


def rule_consecutive_increasing_deposits(
    event: Event, state: UserState
) -> AlertCode | None:
    if (
        event.type == EventType.DEPOSIT
        and state.deposit_streak >= CONSECUTIVE_INCREASING_DEPOSIT_COUNT
    ):
        return AlertCode.CONSECUTIVE_INCREASING_DEPOSITS
    return None


def rule_high_deposit_total_in_window(
    event: Event, state: UserState
) -> AlertCode | None:
    if event.type != EventType.DEPOSIT:
        return None
    if state.window_total > WINDOW_DEPOSIT_TOTAL_THRESHOLD:
        return AlertCode.HIGH_DEPOSITS_IN_WINDOW
    return None


_ALL_RULES = (
    rule_large_withdrawal,
    rule_consecutive_withdrawals,
    rule_consecutive_increasing_deposits,
    rule_high_deposit_total_in_window,
)


def evaluate(event: Event, state: UserState) -> list[AlertCode]:
    """Run all rules against post-update state; collect every fired code.

    The empty rules list is normal — most events produce no alert.
    """
    return [
        code
        for rule in _ALL_RULES
        if (code := rule(event, state)) is not None
    ]
