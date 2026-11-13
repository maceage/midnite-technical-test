import pytest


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

    @pytest.mark.parametrize("amount", ["0.01", "0.001", "1e3", "1000000000000.00"])
    def test_unusual_but_valid_amounts_are_accepted(self, client, amount):
        r = client.post("/event", json={
            "type": "deposit", "amount": amount, "user_id": 1, "time": 0,
        })
        assert r.status_code == 200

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
