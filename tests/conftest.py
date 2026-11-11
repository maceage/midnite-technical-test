import pytest
from fastapi.testclient import TestClient

from alerting.main import create_app
from alerting.state import StateStore


@pytest.fixture
def client() -> TestClient:
    """App with a fresh store per test — total isolation."""
    return TestClient(create_app(StateStore()))


@pytest.fixture
def post(client):
    """Shorthand: POST an event, return parsed JSON."""
    def _post(**overrides) -> dict:
        payload = {"type": "deposit", "amount": "10.00", "user_id": 1, "time": 0}
        payload.update(overrides)
        r = client.post("/event", json=payload)
        assert r.status_code == 200
        return r.json()
    return _post