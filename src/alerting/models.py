"""Request/response schemas for the /event endpoint."""

from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from alerting.constants import (
    AMOUNT_DECIMAL_PLACES,
    AMOUNT_MAX_DIGITS,
    EVENT_ID_MAX_LENGTH,
    AlertCode,
    EventType,
)


class Event(BaseModel):
    """An inbound user action.

    Validation decisions (documented in README):
    - `amount` arrives as a string per the spec (a JSON number is also
      accepted); coerced to Decimal to avoid binary floating-point drift
      when summing across the 30s window.
    - Amounts must be strictly positive — a zero/negative deposit or
      withdrawal isn't a meaningful action, so we reject it (422).
    - Amounts have at most 2 decimal places and 12 digits: they are
      money, and an unbounded magnitude can overflow the window sum.
    - `type` restricted to the two values the brief defines.
    - `user_id` must be a positive integer.
    - `event_id` is an optional client-supplied id. A repeat of a recently
      seen id for the same user is treated as a retry: it returns the
      original response and does not change state.
    - `time` is an int per the spec; we also require it to be
      non-negative. Per-user ordering is checked in state.py and
      reported as 409 by main.py, since window pruning depends on it.
    """

    model_config = ConfigDict(extra="forbid")

    type: EventType
    amount: Decimal = Field(
        gt=Decimal("0"),
        decimal_places=AMOUNT_DECIMAL_PLACES,
        max_digits=AMOUNT_MAX_DIGITS,
    )
    user_id: int = Field(gt=0)
    time: int = Field(ge=0)
    event_id: str | None = Field(
        default=None, min_length=1, max_length=EVENT_ID_MAX_LENGTH
    )


class EventResponse(BaseModel):
    """Response returned for each processed event."""

    alert: bool
    alert_codes: list[AlertCode]
    user_id: int
