import logging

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

    def test_reads_api_key(self):
        assert Settings.from_env({"ALERTING_API_KEY": "s3cret"}).api_key == "s3cret"
        assert Settings.from_env({}).api_key is None

    def test_reads_lock_file(self, tmp_path):
        path = tmp_path / "x.lock"
        assert Settings.from_env({"ALERTING_LOCK_FILE": str(path)}).lock_file == path

    def test_api_key_is_not_in_repr(self):
        assert "s3cret" not in repr(Settings(api_key="s3cret"))

    def test_empty_api_key_is_rejected(self):
        """An empty key would be easy to set by accident and match any
        empty header, so it is an error rather than 'auth on'."""
        with pytest.raises(ValueError):
            Settings.from_env({"ALERTING_API_KEY": ""})

    @pytest.mark.parametrize("value", ["0", "-1", "abc"])
    def test_rejects_invalid_values_naming_the_variable(self, value):
        with pytest.raises(ValueError, match="ALERTING_MAX_WINDOW_DEPOSITS"):
            Settings.from_env({"ALERTING_MAX_WINDOW_DEPOSITS": value})

    def test_configured_window_cap_applies_to_the_app(self):
        assert MAX_WINDOW_DEPOSITS != 2
        client = TestClient(create_app(Settings(max_window_deposits=2)))
        body = {"type": "deposit", "amount": "1.00", "user_id": 1, "time": 0}
        assert client.post("/event", json=body).status_code == 200
        assert client.post("/event", json=body).status_code == 200
        assert client.post("/event", json=body).status_code == 429


class TestApiKey:
    """With api_key set, /event requires a matching X-API-Key header."""

    BODY = {"type": "deposit", "amount": "1.00", "user_id": 1, "time": 0}

    @pytest.fixture
    def secured(self):
        return TestClient(create_app(Settings(api_key="s3cret")))

    def test_correct_key_is_accepted(self, secured):
        r = secured.post("/event", json=self.BODY, headers={"X-API-Key": "s3cret"})
        assert r.status_code == 200

    @pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong"},
                                         {"X-API-Key": ""}])
    def test_missing_or_wrong_key_returns_401(self, secured, headers):
        r = secured.post("/event", json=self.BODY, headers=headers)
        assert r.status_code == 401
        [error] = r.json()["detail"]
        assert error["type"] == "invalid_api_key"
        assert error["loc"] == ["header", "x-api-key"]

    def test_rejected_request_does_not_change_state(self, secured):
        good = {"X-API-Key": "s3cret"}
        withdraw = dict(self.BODY, type="withdraw")
        secured.post("/event", json=withdraw, headers=good)
        secured.post("/event", json=withdraw, headers={})
        r = secured.post("/event", json=withdraw, headers=good)
        assert r.json()["alert"] is False   # a run of two, not three

    def test_docs_are_hidden_when_secured(self, secured):
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert secured.get(path).status_code == 404

    def test_docs_are_served_when_open(self, client):
        assert client.get("/docs").status_code == 200
        assert client.get("/openapi.json").status_code == 200

    def test_health_needs_no_key(self, secured):
        assert secured.get("/health").status_code == 200

    def test_no_key_configured_means_open(self, client):
        assert client.post("/event", json=self.BODY).status_code == 200

    def test_startup_warns_when_unauthenticated(self, caplog, tmp_path):
        with (
            caplog.at_level(logging.WARNING, logger="alerting.main"),
            TestClient(create_app(Settings(lock_file=tmp_path / "lock"))),
        ):
            pass
        assert "unauthenticated" in caplog.text

    def test_startup_is_quiet_when_secured(self, caplog, tmp_path):
        settings = Settings(api_key="s3cret", lock_file=tmp_path / "lock")
        with (
            caplog.at_level(logging.WARNING, logger="alerting.main"),
            TestClient(create_app(settings)),
        ):
            pass
        assert "unauthenticated" not in caplog.text
