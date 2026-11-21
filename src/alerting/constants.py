"""Business constants: alert codes and rule thresholds.

Single source of truth for the numbers the brief defines, plus the
input and memory limits added beyond it (whose defaults config.py
lets a deployment override). Keeping
thresholds here (rather than inline in rules.py) makes every
ambiguity decision greppable and demonstrates the values are business
rules, not magic numbers.
"""

from decimal import Decimal
from enum import IntEnum, StrEnum, unique

# --- Event types -----------------------------------------------------

@unique
class EventType(StrEnum):
    """The two user actions the brief defines."""

    DEPOSIT = "deposit"
    WITHDRAW = "withdraw"


# --- Rule thresholds -------------------------------------------------

#: Rule 1100: alert when a withdrawal amount is strictly greater than this.
LARGE_WITHDRAWAL_THRESHOLD = Decimal("100")

#: Rule 123: alert when the 30-second deposit total is strictly greater
#: than this ("exceeds" — exactly 200 does NOT alert).
WINDOW_DEPOSIT_TOTAL_THRESHOLD = Decimal("200")

#: Rule 30: number of consecutive withdrawals required to alert.
CONSECUTIVE_WITHDRAWAL_COUNT = 3

#: Rule 300: number of strictly increasing consecutive deposits required.
CONSECUTIVE_INCREASING_DEPOSIT_COUNT = 3

#: Rule 123: width of the rolling window in event-time units. The window
#: is the CLOSED interval [t - 30, t] — deposits exactly 30 apart stack.
WINDOW_SECONDS = 30

# --- Input limits ----------------------------------------------------

#: Amounts are money: at most 2 decimal places (pence/cents).
AMOUNT_DECIMAL_PLACES = 2

#: At most 12 significant digits, i.e. up to 9,999,999,999.99. Bounding
#: the magnitude keeps window sums far from Decimal overflow, which an
#: unbounded amount such as "9e999999" would otherwise trigger (500).
AMOUNT_MAX_DIGITS = 12

#: Longest accepted client-supplied event_id.
EVENT_ID_MAX_LENGTH = 64

#: Most deposits one user may have inside a single 30-second window.
#: Each costs memory until it ages out, and events can share a time, so
#: without a cap one client could grow the window without bound. Far
#: above anything legitimate. Code 123 usually fires long before this,
#: but not always: 1000 deposits of 0.01 total only 10.
MAX_WINDOW_DEPOSITS = 1000

#: Most users whose state is held in memory. Beyond this the least
#: recently active user is evicted, losing their streaks and window, so
#: their next event starts fresh. Bounds memory in a long-running process.
MAX_TRACKED_USERS = 100_000

#: Most deposits plus remembered event_ids held across ALL users. The
#: per-user caps multiply by the user cap (100k x 2k = 200M items, tens
#: of GB at the rate measured below), so
#: they alone don't bound memory; this does. With every default limit
#: full and every item at its largest, state measures ~400 MiB
#: (scripts/measure_memory.py). Beyond it, least recently active users
#: are evicted until back under budget.
MAX_STORED_ITEMS = 1_000_000

# --- Idempotency -----------------------------------------------------

#: How many recent event_ids are remembered per user for de-duplicating
#: client retries. Older ids are forgotten, so a retry arriving after
#: this many newer events would be processed again.
MAX_REMEMBERED_EVENT_IDS = 1000

# --- Alert codes ------------------------------------------------------

@unique
class AlertCode(IntEnum):
    """Codes raised by the rule engine; values mirror the brief."""

    #: Three consecutive withdrawals (rolling re-fire once streak >= 3).
    THREE_CONSECUTIVE_WITHDRAWALS = 30

    #: Total deposited within the rolling 30s window exceeds 200.
    HIGH_DEPOSITS_IN_WINDOW = 123

    #: Three consecutive strictly increasing deposits; withdrawals
    #: interleaved between deposits are ignored per the brief.
    CONSECUTIVE_INCREASING_DEPOSITS = 300

    #: A single withdrawal strictly over 100.
    LARGE_WITHDRAWAL = 1100