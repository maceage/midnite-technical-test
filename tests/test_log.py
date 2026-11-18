import json
import logging
import logging.config

import pytest

from alerting.log import LOGGING_CONFIG, JsonFormatter

CONFIGURED = list(LOGGING_CONFIG["loggers"])


@pytest.fixture
def applied_config():
    """Apply LOGGING_CONFIG, then restore the loggers it touched so
    other tests' caplog capture still works."""
    saved = {
        name: (lg.handlers[:], lg.level, lg.propagate)
        for name in CONFIGURED
        if (lg := logging.getLogger(name))
    }
    logging.config.dictConfig(LOGGING_CONFIG)
    yield
    for name, (handlers, level, propagate) in saved.items():
        lg = logging.getLogger(name)
        lg.handlers, lg.level, lg.propagate = handlers, level, propagate


class TestJsonFormatter:

    def test_fields_are_merged_into_the_object(self):
        record = logging.LogRecord("alerting.main", logging.WARNING, "", 0,
                                   "alert", None, None)
        record.fields = {"user_id": 1, "codes": [1100]}
        line = json.loads(JsonFormatter().format(record))
        assert line["message"] == "alert"
        assert line["level"] == "WARNING"
        assert line["user_id"] == 1
        assert "timestamp" in line

    def test_record_without_fields_still_renders(self):
        record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0,
                                   "%s %s", ("GET", "/health"), None)
        assert json.loads(JsonFormatter().format(record))["message"] == "GET /health"


class TestLoggingConfig:

    @pytest.mark.parametrize("name", ["alerting", "uvicorn", "uvicorn.access"])
    def test_app_and_uvicorn_loggers_emit_json(self, applied_config, name):
        # pytest attaches its own capture handlers too; ours must be there.
        assert any(
            isinstance(h.formatter, JsonFormatter)
            for h in logging.getLogger(name).handlers
        )

    def test_importing_the_app_configures_nothing(self):
        """Logging is set up by the entry point, not as an import side
        effect."""
        import alerting.main  # noqa: F401

        assert all(
            not isinstance(h.formatter, JsonFormatter)
            for h in logging.getLogger("alerting").handlers
        )
