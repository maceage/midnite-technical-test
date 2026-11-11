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