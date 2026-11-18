from fastapi.testclient import TestClient

from alerting.config import Settings
from alerting.main import create_app


def _metrics(client, **headers) -> dict[str, float]:
    r = client.get("/metrics", headers=headers)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    return {
        name: float(value)
        for line in r.text.splitlines()
        if line and not line.startswith("#")
        for name, value in [line.rsplit(" ", 1)]
    }


class TestMetrics:

    def test_counts_responses_alerts_and_store_size(self, client, post):
        post(type="withdraw", amount="150.00", time=0)       # 1100
        post(amount="10.00", time=1, user_id=2)
        client.post("/event", json={"type": "bogus"})        # 422
        m = _metrics(client)
        assert m['alerting_event_responses_total{status="200"}'] == 2
        assert m['alerting_event_responses_total{status="422"}'] == 1
        assert m['alerting_alerts_total{code="1100"}'] == 1
        assert m["alerting_tracked_users"] == 2
        assert m["alerting_stored_items"] == 1                # one deposit

    def test_retry_does_not_count_alerts_twice(self, post, client):
        post(type="withdraw", amount="150.00", time=0, event_id="a")
        post(type="withdraw", amount="150.00", time=0, event_id="a")
        m = _metrics(client)
        assert m['alerting_alerts_total{code="1100"}'] == 1
        assert m['alerting_event_responses_total{status="200"}'] == 2

    def test_counts_evictions_by_reason(self):
        client = TestClient(create_app(Settings(max_tracked_users=1)))
        for user_id in (1, 2, 3):
            client.post("/event", json={
                "type": "deposit", "amount": "1.00", "user_id": user_id, "time": 0,
            })
        m = _metrics(client)
        assert m['alerting_evictions_total{reason="max_tracked_users"}'] == 2
        assert m["alerting_tracked_users"] == 1

    def test_requires_the_api_key_when_configured(self):
        client = TestClient(create_app(Settings(api_key="s3cret")))
        assert client.get("/metrics").status_code == 401
        client.post("/event", json={"type": "deposit"})       # 401 counted
        m = _metrics(client, **{"X-API-Key": "s3cret"})
        assert m['alerting_event_responses_total{status="401"}'] == 1
