import pytest
from fastapi.testclient import TestClient

from alerting.config import Settings
from alerting.main import create_app


class TestSchemaRejection:
    """Malformed payloads return 422 with field-level detail."""

    @pytest.mark.parametrize("payload", [
        {},                                        # empty
        {"type": "deposit", "amount": "10.00"},   # missing user_id/time
        {"type": "transfer", "amount": "10.00", "user_id": 1, "time": 0},
        {"type": "deposit", "amount": "-5.00", "user_id": 1, "time": 0},
        {"type": "deposit", "amount": "0.00", "user_id": 1, "time": 0},
        {"type": "deposit", "amount": "abc", "user_id": 1, "time": 0},
        {"type": "deposit", "amount": "10.00", "user_id": 0, "time": 0},
        {"type": "deposit", "amount": "10.00", "user_id": 1, "time": -1},
        {"type": "deposit", "amount": "10.00", "user_id": 1, "time": 0, "extra": 1},
    ])
    def test_invalid_payloads_return_422(self, client, payload):
        r = client.post("/event", json=payload)
        assert r.status_code == 422

    def test_malformed_json_returns_422_like_other_validation_errors(self, client):
        """FastAPI folds unparseable bodies into its 422 validation pathway
        rather than distinguishing them as 400s. That's accepted behaviour
        here — one consistent error shape for all malformed input."""
        r = client.post(
            "/event",
            content=b"{not json",
            headers={"Content-Type": "application/json"},
        )
        assert r.status_code == 422

    def test_non_string_amount_is_accepted_leniently(self, client):
        """Documented leniency: numeric JSON amounts are coerced, not rejected."""
        r = client.post("/event", json={
            "type": "deposit", "amount": 42.00, "user_id": 1, "time": 0,
        })
        assert r.status_code == 200

    @pytest.mark.parametrize("payload", [
        {"type": "Deposit", "amount": "10.00", "user_id": 1, "time": 0},
        {"type": "withdrawal", "amount": "10.00", "user_id": 1, "time": 0},
        {"type": None, "amount": "10.00", "user_id": 1, "time": 0},
        {"type": "deposit", "amount": None, "user_id": 1, "time": 0},
        {"type": "deposit", "amount": "", "user_id": 1, "time": 0},
        {"type": "deposit", "amount": "NaN", "user_id": 1, "time": 0},
        {"type": "deposit", "amount": "Infinity", "user_id": 1, "time": 0},
        {"type": "deposit", "amount": ["10.00"], "user_id": 1, "time": 0},
        {"type": "deposit", "amount": "10.00", "user_id": 1.5, "time": 0},
        {"type": "deposit", "amount": "10.00", "user_id": 1, "time": 1.5},
        {"type": "deposit", "amount": "10.00", "user_id": 1, "time": 0,
         "event_id": ""},
        {"type": "deposit", "amount": "10.00", "user_id": 1, "time": 0,
         "event_id": "x" * 65},
        {"type": "deposit", "amount": "10.00", "user_id": 1, "time": 0,
         "event_id": 5},
    ])
    def test_wrong_values_and_types_return_422(self, client, payload):
        r = client.post("/event", json=payload)
        assert r.status_code == 422

    @pytest.mark.parametrize("missing", ["type", "amount", "user_id", "time"])
    def test_each_field_is_required(self, client, missing):
        payload = {"type": "deposit", "amount": "10.00", "user_id": 1, "time": 0}
        del payload[missing]
        r = client.post("/event", json=payload)
        assert r.status_code == 422
        assert ["body", missing] in [e["loc"] for e in r.json()["detail"]]

    @pytest.mark.parametrize("body", [
        [{"type": "deposit", "amount": "10.00", "user_id": 1, "time": 0}],
        "deposit",
        5,
        None,
    ])
    def test_non_object_bodies_return_422(self, client, body):
        r = client.post("/event", json=body)
        assert r.status_code == 422

    @pytest.mark.parametrize("amount", [
        "0.001",               # sub-penny
        "10.005",
        "10000000000.00",      # 13 digits
        "9e999999",            # would overflow the window sum
    ])
    def test_out_of_range_amounts_return_422(self, client, amount):
        r = client.post("/event", json={
            "type": "deposit", "amount": amount, "user_id": 1, "time": 0,
        })
        assert r.status_code == 422
        assert r.json()["detail"][0]["loc"] == ["body", "amount"]

    def test_error_detail_names_the_offending_field(self, client):
        r = client.post("/event", json={
            "type": "deposit", "amount": "-1", "user_id": 1, "time": 0,
        })
        [error] = r.json()["detail"]
        assert error["loc"] == ["body", "amount"]
        assert error["type"] == "greater_than"

    def test_only_post_is_allowed(self, client):
        r = client.get("/event")
        assert r.status_code == 405


class TestSchemaAcceptance:
    """Valid edge-of-range payloads are accepted."""

    @pytest.mark.parametrize("amount", ["0.01", "1e3", "100.010", "9999999999.99"])
    def test_unusual_but_valid_amounts_are_accepted(self, client, amount):
        r = client.post("/event", json={
            "type": "deposit", "amount": amount, "user_id": 1, "time": 0,
        })
        assert r.status_code == 200

    def test_maximum_amounts_sum_without_overflow(self, client):
        """Regression: unbounded amounts like "9e999999" overflowed the
        window sum and returned 500. The largest valid amounts must sum
        cleanly."""
        for t in range(3):
            r = client.post("/event", json={
                "type": "deposit", "amount": "9999999999.99", "user_id": 1, "time": t,
            })
            assert r.status_code == 200
        assert r.json()["alert_codes"] == [123]

    def test_smallest_valid_user_id_and_time(self, client):
        r = client.post("/event", json={
            "type": "withdraw", "amount": "10.00", "user_id": 1, "time": 0,
        })
        assert r.json() == {"alert": False, "alert_codes": [], "user_id": 1}

    def test_rejected_event_does_not_change_state(self, client, post):
        """A 422 must not count towards any streak: valid, invalid, valid
        is a run of two withdrawals, not three."""
        post(type="withdraw", amount="1.00", time=0)
        bad = client.post("/event", json={
            "type": "withdraw", "amount": "0", "user_id": 1, "time": 1,
        })
        assert bad.status_code == 422
        r = post(type="withdraw", amount="1.00", time=2)
        assert r["alert"] is False


class TestEventOrdering:
    """Per-user time must not go backwards; other users are unaffected."""

    def test_earlier_time_for_same_user_returns_409(self, client, post):
        post(time=10)
        r = client.post("/event", json={
            "type": "deposit", "amount": "10.00", "user_id": 1, "time": 9,
        })
        assert r.status_code == 409
        [error] = r.json()["detail"]
        assert error["type"] == "out_of_order"
        assert error["loc"] == ["body", "time"]

    def test_rejected_event_does_not_count_towards_streak(self, client, post):
        post(type="withdraw", amount="1.00", time=10)
        bad = client.post("/event", json={
            "type": "withdraw", "amount": "1.00", "user_id": 1, "time": 5,
        })
        assert bad.status_code == 409
        r = post(type="withdraw", amount="1.00", time=11)
        assert r["alert"] is False  # a run of two, not three

    def test_other_users_have_independent_clocks(self, post):
        post(time=100, user_id=1)
        r = post(time=0, user_id=2)
        assert r["alert"] is False


class TestWindowCap:
    """Deposits beyond the per-user window cap are refused."""

    @pytest.fixture
    def capped(self):
        return TestClient(create_app(Settings(max_window_deposits=2)))

    @staticmethod
    def _deposit(client, time=0):
        return client.post("/event", json={
            "type": "deposit", "amount": "1.00", "user_id": 1, "time": time,
        })

    def test_deposit_beyond_window_cap_returns_429(self, capped):
        self._deposit(capped)
        self._deposit(capped)
        assert self._deposit(capped).status_code == 429

    def test_429_says_when_a_slot_frees(self, capped):
        """Oldest deposit at t=0 leaves the window [t-30, t] at t=31;
        asked at t=10, that is 21 seconds away."""
        self._deposit(capped, time=0)
        self._deposit(capped, time=5)
        r = self._deposit(capped, time=10)
        assert r.headers["Retry-After"] == "21"
        assert r.json()["detail"][0]["ctx"] == {"retry_at": 31}
        assert self._deposit(capped, time=31).status_code == 200

    def test_429_uses_the_common_error_shape(self, capped):
        self._deposit(capped)
        self._deposit(capped)
        [error] = self._deposit(capped).json()["detail"]
        assert error["type"] == "window_full"
        assert error["loc"] == ["body", "amount"]

    def test_room_returns_once_deposits_age_out(self, capped):
        self._deposit(capped)
        self._deposit(capped)
        assert self._deposit(capped, time=31).status_code == 200
