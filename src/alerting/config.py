"""Operational settings, overridable through environment variables.

Rule thresholds are business rules and stay fixed in constants.py; the
values here are capacity limits and the API key, which may reasonably
differ between deployments. Limit defaults come from constants.py.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field

from alerting.constants import (
    MAX_REMEMBERED_EVENT_IDS,
    MAX_STORED_ITEMS,
    MAX_TRACKED_USERS,
    MAX_WINDOW_DEPOSITS,
)

ENV_PREFIX = "ALERTING_"

_LIMITS = (
    "max_tracked_users",
    "max_window_deposits",
    "max_remembered_event_ids",
    "max_stored_items",
)


@dataclass(frozen=True, slots=True)
class Settings:
    max_tracked_users: int = MAX_TRACKED_USERS
    max_window_deposits: int = MAX_WINDOW_DEPOSITS
    max_remembered_event_ids: int = MAX_REMEMBERED_EVENT_IDS
    max_stored_items: int = MAX_STORED_ITEMS
    #: If set, POST /event requires a matching X-API-Key header. Unset
    #: keeps the brief's curl example working as written.
    api_key: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.api_key == "":
            raise ValueError("api_key must not be empty")
        for name in _LIMITS:
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be at least 1")
        # One user at their caps must fit, or the budget could only be
        # met by evicting the user whose event is being processed.
        per_user = self.max_window_deposits + self.max_remembered_event_ids
        if self.max_stored_items < per_user:
            raise ValueError(
                "max_stored_items must be at least max_window_deposits + "
                f"max_remembered_event_ids ({per_user})"
            )

    @classmethod
    def from_env(cls, environ: Mapping[str, str] = os.environ) -> "Settings":
        """Build settings from ALERTING_<FIELD> variables, e.g.
        ALERTING_MAX_TRACKED_USERS=5000 or ALERTING_API_KEY=...; unset
        variables keep defaults."""
        limits = {
            name: _positive_int(environ, ENV_PREFIX + name.upper())
            for name in _LIMITS
            if ENV_PREFIX + name.upper() in environ
        }
        return cls(**limits, api_key=environ.get(ENV_PREFIX + "API_KEY"))


def _positive_int(environ: Mapping[str, str], var: str) -> int:
    """Parse `var`, naming it in the error so a bad deployment setting
    is easy to find."""
    raw = environ[var]
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value < 1:
        raise ValueError(f"{var} must be a positive integer, got {raw!r}")
    return value
