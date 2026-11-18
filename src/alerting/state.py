"""In-memory per-user state backing the rule engine.

Design notes:
- State is keyed by user_id: rule evaluation never crosses users.
- The 30-second deposit window is a deque of (time, amount) pairs,
  pruned lazily from the left, giving O(1) amortised eviction. A
  running total is kept alongside it so rule 123 never re-sums.
- Streak tracking for alerts 30 and 300 uses small, explicit fields
  rather than retained full history — each rule only needs the
  minimum to make its next decision.
"""

from collections import OrderedDict, deque
from dataclasses import dataclass, field
from decimal import Decimal

from alerting.constants import (
    MAX_REMEMBERED_EVENT_IDS,
    MAX_TRACKED_USERS,
    MAX_WINDOW_DEPOSITS,
    WINDOW_SECONDS,
    AlertCode,
    EventType,
)


class OutOfOrderEventError(ValueError):
    """An event's time is earlier than the user's previous event."""


class WindowFullError(ValueError):
    """The user already has MAX_WINDOW_DEPOSITS deposits in the window."""


@dataclass(frozen=True, slots=True)
class WindowDeposit:
    """A deposit retained for the rolling-window sum (rule 123)."""

    time: int
    amount: Decimal


@dataclass(slots=True)
class UserState:
    """Mutable per-user tracking needed by the alert rules.

    Attributes:
        deposit_window: Deposits within the last 30s (rule 123),
            oldest-first; pruned on each deposit before evaluation.
        window_total: Sum of the amounts in `deposit_window`, maintained
            incrementally on append and prune.
        last_deposit_amount: Amount of the most recent deposit
            (None if none yet) — the "previous deposit" for rule 300.
        deposit_streak: Length of the current run of strictly
            increasing deposits; reset to 1 by any deposit that is
            <= the previous one. Withdrawals do not reset it.
        withdrawal_streak: Length of the current run of consecutive
            withdrawals; any deposit resets it to 0.
        last_event_time: Time of the user's most recent event (None if
            none yet), used to reject out-of-order events.
        recent_events: Alert codes returned for the user's most recent
            event_ids, oldest-first, capped at MAX_REMEMBERED_EVENT_IDS.
    """

    deposit_window: deque[WindowDeposit] = field(
        default_factory=lambda: deque()
    )
    window_total: Decimal = Decimal("0")
    last_deposit_amount: Decimal | None = None
    deposit_streak: int = 0
    withdrawal_streak: int = 0
    last_event_time: int | None = None
    recent_events: OrderedDict[str, list[AlertCode]] = field(
        default_factory=OrderedDict
    )

    def prune_window(self, now: int) -> None:
        """Drop deposits older than WINDOW_SECONDS relative to `now`.

        Boundary decision (documented in README): a deposit at exactly
        `now - WINDOW_SECONDS` is still counted — the window is the
        closed interval [now - 30, now]. Pruning is lazy: only called
        when a new deposit arrives, so stale entries cost nothing
        while idle.
        """
        cutoff = now - WINDOW_SECONDS
        while self.deposit_window and self.deposit_window[0].time < cutoff:
            self.window_total -= self.deposit_window.popleft().amount

    def codes_for(self, event_id: str) -> list[AlertCode] | None:
        """Codes previously returned for `event_id`, or None if unseen."""
        return self.recent_events.get(event_id)

    def remember(self, event_id: str, codes: list[AlertCode]) -> None:
        """Record the response for `event_id`, forgetting the oldest id
        once more than MAX_REMEMBERED_EVENT_IDS are held."""
        self.recent_events[event_id] = codes
        if len(self.recent_events) > MAX_REMEMBERED_EVENT_IDS:
            self.recent_events.popitem(last=False)

    def observe(self, type_: EventType, time: int, amount: Decimal) -> None:
        """Record any event, dispatching on its type.

        Raises OutOfOrderEventError if the event is earlier than the
        previous one (window pruning relies on times never going
        backwards; equal times are allowed), or WindowFullError if a
        deposit would exceed MAX_WINDOW_DEPOSITS. Either way the event
        is not recorded.
        """
        if self.last_event_time is not None and time < self.last_event_time:
            raise OutOfOrderEventError(
                f"time {time} is earlier than previous event time "
                f"{self.last_event_time}"
            )
        if type_ == EventType.DEPOSIT:
            self.prune_window(time)
            if len(self.deposit_window) >= MAX_WINDOW_DEPOSITS:
                raise WindowFullError(
                    f"more than {MAX_WINDOW_DEPOSITS} deposits in the window"
                )
        self.last_event_time = time
        if type_ == EventType.WITHDRAW:
            self.observe_withdrawal()
        else:
            self.observe_deposit(time=time, amount=amount)

    def observe_withdrawal(self) -> None:
        """Record a withdrawal event (rule 30 counting, rule 300 no-op)."""
        self.withdrawal_streak += 1

    def observe_deposit(self, time: int, amount: Decimal) -> None:
        """Record a deposit event (rule 123 window, rule 300 streak).

        Resets the withdrawal streak; rules evaluate the post-update state."""
        self.prune_window(time)
        self.deposit_window.append(WindowDeposit(time=time, amount=amount))
        self.window_total += amount
        self.withdrawal_streak = 0
        previous = self.last_deposit_amount
        self.last_deposit_amount = amount
        self.deposit_streak = (
            self.deposit_streak + 1
            if previous is not None and amount > previous
            else 1
        )


class StateStore:
    """Thread-safe-by-construction single-process store keyed by user_id.

    Concurrency note (README material): with FastAPI's default async
    handlers this map is only touched from the event loop thread, so no
    lock is required. If handlers were declared `def`, they'd run in the
    threadpool and a lock would become mandatory — noted so the choice
    is visible rather than accidental.

    Holds at most `max_users` users, evicting the least recently active
    one when a new user would exceed it.
    """

    def __init__(self, max_users: int = MAX_TRACKED_USERS) -> None:
        self._max_users = max_users
        self._users: OrderedDict[int, UserState] = OrderedDict()

    def __len__(self) -> int:
        return len(self._users)

    def get_or_create(self, user_id: int) -> UserState:
        state = self._users.get(user_id)
        if state is None:
            state = UserState()
            self._users[user_id] = state
            if len(self._users) > self._max_users:
                self._users.popitem(last=False)
        else:
            self._users.move_to_end(user_id)
        return state