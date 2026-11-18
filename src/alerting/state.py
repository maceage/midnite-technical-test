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

import logging
from collections import Counter, OrderedDict, deque
from dataclasses import dataclass, field
from decimal import Decimal

from alerting.config import Settings
from alerting.constants import (
    MAX_REMEMBERED_EVENT_IDS,
    MAX_WINDOW_DEPOSITS,
    WINDOW_SECONDS,
    AlertCode,
    EventType,
)

logger = logging.getLogger(__name__)


class OutOfOrderEventError(ValueError):
    """An event's time is earlier than the user's previous event."""


class WindowFullError(ValueError):
    """The user's deposit window is already at its cap.

    `retry_after` is how many time units until the oldest deposit ages
    out of the window, freeing a slot.
    """

    def __init__(self, message: str, retry_after: int) -> None:
        super().__init__(message)
        self.retry_after = retry_after


@dataclass(frozen=True, slots=True)
class WindowDeposit:
    """A deposit retained for the rolling-window sum (rule 123)."""

    time: int
    amount: Decimal


@dataclass(frozen=True, slots=True)
class RememberedEvent:
    """An accepted event kept by event_id, to answer and check retries."""

    type: EventType
    time: int
    amount: Decimal
    codes: tuple[AlertCode, ...]

    def matches(self, type_: EventType, time: int, amount: Decimal) -> bool:
        """True if a retry carries the same payload as the original."""
        return (self.type, self.time, self.amount) == (type_, time, amount)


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
        recent_events: The user's most recent accepted events by
            event_id, oldest-first, capped at max_remembered_event_ids.
        max_window_deposits, max_remembered_event_ids: Per-user caps,
            set from Settings by the store.
    """

    deposit_window: deque[WindowDeposit] = field(
        default_factory=lambda: deque()
    )
    window_total: Decimal = Decimal("0")
    last_deposit_amount: Decimal | None = None
    deposit_streak: int = 0
    withdrawal_streak: int = 0
    last_event_time: int | None = None
    recent_events: OrderedDict[str, RememberedEvent] = field(
        default_factory=OrderedDict
    )
    max_window_deposits: int = MAX_WINDOW_DEPOSITS
    max_remembered_event_ids: int = MAX_REMEMBERED_EVENT_IDS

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

    @property
    def stored_items(self) -> int:
        """Deposits plus remembered event_ids: what the store budgets."""
        return len(self.deposit_window) + len(self.recent_events)

    def recall(self, event_id: str) -> RememberedEvent | None:
        """The event previously accepted as `event_id`, or None."""
        return self.recent_events.get(event_id)

    def remember(self, event_id: str, event: RememberedEvent) -> None:
        """Record an accepted event, forgetting the oldest id once more
        than max_remembered_event_ids are held."""
        self.recent_events[event_id] = event
        if len(self.recent_events) > self.max_remembered_event_ids:
            self.recent_events.popitem(last=False)

    def observe(self, type_: EventType, time: int, amount: Decimal) -> None:
        """Record any event, dispatching on its type.

        Raises OutOfOrderEventError if the event is earlier than the
        previous one (window pruning relies on times never going
        backwards; equal times are allowed), or WindowFullError if a
        deposit would exceed max_window_deposits. Either way the event
        is not recorded.
        """
        if self.last_event_time is not None and time < self.last_event_time:
            raise OutOfOrderEventError(
                f"time {time} is earlier than previous event time "
                f"{self.last_event_time}"
            )
        if type_ == EventType.DEPOSIT:
            self.prune_window(time)
            if len(self.deposit_window) >= self.max_window_deposits:
                oldest = self.deposit_window[0].time
                raise WindowFullError(
                    f"more than {self.max_window_deposits} deposits in the window",
                    retry_after=oldest + WINDOW_SECONDS + 1 - time,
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

    Bounds memory two ways, evicting the least recently active users
    (with a log line) to stay within both:
    - at most `settings.max_tracked_users` users;
    - at most `settings.max_stored_items` deposits plus remembered ids
      in total, checked by `account()` after each event.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or Settings()
        self._users: OrderedDict[int, UserState] = OrderedDict()
        self._sizes: dict[int, int] = {}
        self._stored_items = 0
        #: Evictions so far, by the limit that caused them.
        self.evictions: Counter[str] = Counter()

    def __len__(self) -> int:
        return len(self._users)

    @property
    def stored_items(self) -> int:
        return self._stored_items

    def get_or_create(self, user_id: int) -> UserState:
        state = self._users.get(user_id)
        if state is None:
            state = UserState(
                max_window_deposits=self._settings.max_window_deposits,
                max_remembered_event_ids=self._settings.max_remembered_event_ids,
            )
            self._users[user_id] = state
            if len(self._users) > self._settings.max_tracked_users:
                self._evict_oldest("max_tracked_users")
        else:
            self._users.move_to_end(user_id)
        return state

    def account(self, user_id: int) -> None:
        """Re-count `user_id`'s stored items after an event, then evict
        other users, least recently active first, while over budget.

        The user just processed is the most recent, so is never chosen
        while anyone else remains; Settings guarantees they fit alone.
        """
        size = self._users[user_id].stored_items
        self._stored_items += size - self._sizes.get(user_id, 0)
        self._sizes[user_id] = size
        while self._stored_items > self._settings.max_stored_items:
            self._evict_oldest("max_stored_items")

    def _evict_oldest(self, reason: str) -> None:
        user_id, _ = self._users.popitem(last=False)
        self._stored_items -= self._sizes.pop(user_id, 0)
        self.evictions[reason] += 1
        # Their streaks, window and remembered event_ids are lost: their
        # next event starts fresh, and a late retry would count again.
        logger.info(
            "user evicted",
            extra={"fields": {"user_id": user_id, "reason": reason}},
        )