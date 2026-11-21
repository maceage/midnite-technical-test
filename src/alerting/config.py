"""Operational settings, overridable through environment variables.

Rule thresholds are business rules and stay fixed in constants.py; the
values here are capacity limits, the API key and the lock file, which
may reasonably differ between deployments. Limit defaults come from
constants.py.
"""

import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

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
    #: Held for the process's lifetime so only one process serves this
    #: state (see lock.py). Give each deliberately separate instance on
    #: a host its own file.
    lock_file: Path = field(
        default_factory=lambda: Path(tempfile.gettempdir()) / "midnite-alerting.lock"
    )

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
        defaults = cls()
        lock_file = environ.get(ENV_PREFIX + "LOCK_FILE")
        return cls(
            max_tracked_users=_limit(environ, "max_tracked_users", defaults),
            max_window_deposits=_limit(environ, "max_window_deposits", defaults),
            max_remembered_event_ids=_limit(
                environ, "max_remembered_event_ids", defaults
            ),
            max_stored_items=_limit(environ, "max_stored_items", defaults),
            api_key=environ.get(ENV_PREFIX + "API_KEY"),
            lock_file=Path(lock_file) if lock_file else defaults.lock_file,
        )


def _limit(environ: Mapping[str, str], name: str, defaults: Settings) -> int:
    var = ENV_PREFIX + name.upper()
    if var not in environ:
        return int(getattr(defaults, name))
    return _positive_int(environ, var)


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
