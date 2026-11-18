import pytest
from fastapi.testclient import TestClient

from alerting.config import Settings
from alerting.constants import MAX_TRACKED_USERS, MAX_WINDOW_DEPOSITS
from alerting.main import create_app


class TestSettingsFromEnv:
    """Capacity limits come from ALERTING_* variables, else defaults."""

    def test_defaults_when_unset(self):
        assert Settings.from_env({}) == Settings()
        assert Settings().max_tracked_users == MAX_TRACKED_USERS

    def test_reads_overrides(self):
        settings = Settings.from_env({
            "ALERTING_MAX_TRACKED_USERS": "50",
            "ALERTING_MAX_WINDOW_DEPOSITS": "7",
            "UNRELATED": "x",
        })
        assert settings.max_tracked_users == 50
        assert settings.max_window_deposits == 7
        assert settings.max_remembered_event_ids == Settings().max_remembered_event_ids

    @pytest.mark.parametrize("value", ["0", "-1", "abc"])
    def test_rejects_invalid_values(self, value):
        with pytest.raises(ValueError):
            Settings.from_env({"ALERTING_MAX_WINDOW_DEPOSITS": value})

    def test_configured_window_cap_applies_to_the_app(self):
        assert MAX_WINDOW_DEPOSITS != 2
        client = TestClient(create_app(Settings(max_window_deposits=2)))
        body = {"type": "deposit", "amount": "1.00", "user_id": 1, "time": 0}
        assert client.post("/event", json=body).status_code == 200
        assert client.post("/event", json=body).status_code == 200
        assert client.post("/event", json=body).status_code == 429
