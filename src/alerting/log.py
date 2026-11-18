"""JSON log output for the alerting service.

Alert records carry their data in a `fields` dict (passed via `extra`)
so they can be indexed by log tooling rather than parsed from text.
Amounts are logged deliberately: an alert can't be investigated
without them, and the record holds no names or contact details.
"""

import json
import logging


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


def configure_logging() -> None:
    """Send the package's logs to stderr as JSON, once."""
    logger = logging.getLogger("alerting")
    if logger.handlers:
        return
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
