"""JSON log output for the alerting service.

Alert records carry their data in a `fields` dict (passed via `extra`)
so they can be indexed by log tooling rather than parsed from text.
Amounts are logged deliberately: an alert can't be investigated
without them, and the record holds no names or contact details.

LOGGING_CONFIG is applied by the server entry point (`python -m
alerting`), not on import, so importing the app has no side effects.
"""

import json
import logging
from typing import Any


class JsonFormatter(logging.Formatter):
    """Render each record as one JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": self.formatTime(record),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        payload.update(getattr(record, "fields", {}))
        return json.dumps(payload)


def _json_logger() -> dict[str, Any]:
    return {"handlers": ["stderr"], "level": "INFO", "propagate": False}


#: dictConfig for the app's and uvicorn's loggers, all as JSON on stderr.
LOGGING_CONFIG: dict[str, Any] = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"json": {"()": JsonFormatter}},
    "handlers": {
        "stderr": {
            "class": "logging.StreamHandler",
            "formatter": "json",
            "stream": "ext://sys.stderr",
        },
    },
    "loggers": {
        "alerting": _json_logger(),
        "uvicorn": _json_logger(),
        "uvicorn.access": _json_logger(),
    },
}
