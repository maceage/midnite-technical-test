"""End-to-end alert behaviour through POST /event.

Each class pins one alert code's documented interpretation; the rule
functions themselves are unit-tested in test_rules.py.
"""

import json
import logging

from fastapi.testclient import TestClient

from alerting.config import Settings
from alerting.log import JsonFormatter
from alerting.main import create_app


class TestLargeWithdrawal:
    """1100: withdrawal amount over 100 (strictly greater)."""

    def test_withdrawal_over_100_alerts(self, post):
        r = post(type="withdraw", amount="100.01")
        assert r == {"alert": True, "alert_codes": [1100], "user_id": 1}

    def test_withdrawal_exactly_100_no_alert(self, post):
        r = post(type="withdraw", amount="100.00")
        assert r["alert"] is False

    def test_deposit_of_any_size_never_fires_1100(self, post):
        r = post(amount="999.00")
        assert 1100 not in r["alert_codes"]

    def test_large_withdrawal_also_advances_streak(self, post):
        """Two prior withdrawals make this the third: 30 fires alongside
        1100, in rule-evaluation order (1100 before 30)."""
        post(type="withdraw", amount="1.00", time=0)
        post(type="withdraw", amount="1.00", time=1)
        r = post(type="withdraw", amount="150.00", time=2)
        assert r["alert_codes"] == [1100, 30]

    def test_one_penny_over_threshold_alerts(self, post):
        """Decimal comparison: 100.01 is strictly over 100."""
        r = post(type="withdraw", amount="100.01")
        assert r["alert_codes"] == [1100]

    def test_each_large_withdrawal_alerts_independently(self, post):
        """1100 is stateless: a deposit in between doesn't suppress it."""
        post(type="withdraw", amount="200.00", time=0)
        post(amount="10.00", time=1)
        r = post(type="withdraw", amount="200.00", time=2)
        assert r["alert_codes"] == [1100]


class TestConsecutiveWithdrawals:
    """30: three consecutive withdrawals; rolling re-fire chosen."""

    def test_third_consecutive_withdrawal_alerts(self, post):
        for t in range(3):
            r = post(type="withdraw", amount="1.00", time=t)
        assert r["alert_codes"] == [30]

    def test_two_withdrawals_is_not_enough(self, post):
        post(type="withdraw", amount="1.00", time=0)
        r = post(type="withdraw", amount="1.00", time=1)
        assert r["alert"] is False

    def test_deposit_resets_the_streak(self, post):
        post(type="withdraw", amount="1.00", time=0)
        post(type="withdraw", amount="1.00", time=1)
        post(amount="1.00", time=2)                      # streak reset
        r = post(type="withdraw", amount="1.00", time=3)  # streak == 1 again
        assert r["alert"] is False

    def test_fourth_consecutive_withdrawal_refires(self, post):
        """Documented decision: rolling semantics, not reset-on-fire."""
        for t in range(4):
            r = post(type="withdraw", amount="1.00", time=t)
        assert r["alert_codes"] == [30]

    def test_deposit_after_streak_does_not_fire_30(self, post):
        for t in range(3):
            post(type="withdraw", amount="1.00", time=t)
        r = post(amount="1.00", time=3)
        assert 30 not in r["alert_codes"]

    def test_streak_needs_three_fresh_withdrawals_after_reset(self, post):
        for t in range(3):
            post(type="withdraw", amount="1.00", time=t)
        post(amount="1.00", time=3)                       # breaks the run
        post(type="withdraw", amount="1.00", time=4)
        r = post(type="withdraw", amount="1.00", time=5)
        assert r["alert"] is False
        r = post(type="withdraw", amount="1.00", time=6)
        assert r["alert_codes"] == [30]

    def test_withdrawal_amount_is_irrelevant_to_streak(self, post):
        """Tiny amounts still count — 30 is about frequency, not size."""
        for t in range(3):
            r = post(type="withdraw", amount="0.01", time=t)
        assert r["alert_codes"] == [30]

    def test_streak_has_no_time_limit(self, post):
        """Consecutive means no deposit in between, however far apart."""
        for t in (0, 10_000, 1_000_000):
            r = post(type="withdraw", amount="1.00", time=t)
        assert r["alert_codes"] == [30]


class TestConsecutiveIncreasingDeposits:
    """300: three strictly increasing consecutive deposits.

    Documented decisions:
    - Withdrawals between deposits do NOT break the streak ("ignored").
    - Equal amounts break the streak (strictly larger required).
    - Rolling re-fire once the streak is >= 3.
    """

    def test_three_increasing_deposits_alert(self, post):
        post(amount="10.00", time=0)
        post(amount="20.00", time=1)
        r = post(amount="30.00", time=2)
        assert r["alert_codes"] == [300]

    def test_withdrawal_between_deposits_is_ignored(self, post):
        post(amount="10.00", time=0)
        post(type="withdraw", amount="5.00", time=1)
        post(amount="20.00", time=2)
        post(type="withdraw", amount="5.00", time=3)
        r = post(amount="30.00", time=4)
        assert 300 in r["alert_codes"]

    def test_equal_amounts_never_extend_the_streak(self, post):
        """The true 'equality breaks the streak' discriminator: three equal
        deposits in a row must not fire — each is not strictly larger."""
        for t in range(3):
            r = post(amount="10.00", time=t)
        assert r["alert"] is False

    def test_equal_amount_restarts_the_run_from_itself(self, post):
        """After the equal pair, the second 10 begins a fresh run, so
        10, 20, 30 is a valid new triple — the fourth deposit alerts."""
        post(amount="10.00", time=0)
        post(amount="10.00", time=1)
        post(amount="20.00", time=2)
        r = post(amount="30.00", time=3)
        assert r["alert_codes"] == [300]

    def test_smaller_deposit_restarts_from_itself(self, post):
        """50, then 20 breaks the run and becomes the new base — so the
        fresh run 20, 30, 40 completes on the fourth deposit."""
        post(amount="50.00", time=0)
        post(amount="20.00", time=1)  # smaller -> fresh run: [20]
        post(amount="30.00", time=2)  # streak 2 (20, 30)
        r = post(amount="40.00", time=3)  # streak 3 (20, 30, 40)
        assert r["alert_codes"] == [300]

    def test_two_increasing_deposits_is_not_enough(self, post):
        post(amount="10.00", time=0)
        r = post(amount="20.00", time=1)
        assert r["alert"] is False

    def test_fourth_increasing_deposit_refires(self, post):
        """Documented decision: rolling semantics apply to 300 too."""
        for t, amount in enumerate(["10.00", "20.00", "30.00", "40.00"]):
            r = post(amount=amount, time=t)
        assert r["alert_codes"] == [300]

    def test_decrease_after_alert_stops_refiring(self, post):
        post(amount="10.00", time=0)
        post(amount="20.00", time=1)
        post(amount="30.00", time=2)
        r = post(amount="25.00", time=3)  # not larger -> fresh run: [25]
        assert r["alert"] is False

    def test_increase_by_one_penny_counts(self, post):
        """Strictly larger is judged on exact Decimal values."""
        post(amount="10.00", time=0)
        post(amount="10.01", time=1)
        r = post(amount="10.02", time=2)
        assert r["alert_codes"] == [300]

    def test_withdrawal_after_triple_does_not_fire_300(self, post):
        """300 re-fires on each further *increasing deposit*; a withdrawal
        is ignored for this rule, so it must not re-emit the code."""
        post(amount="10.00", time=0)
        post(amount="20.00", time=1)
        post(amount="30.00", time=2)
        r = post(type="withdraw", amount="5.00", time=3)
        assert 300 not in r["alert_codes"]

    def test_withdrawals_do_not_reset_streak_after_alert(self, post):
        post(amount="10.00", time=0)
        post(amount="20.00", time=1)
        post(amount="30.00", time=2)
        post(type="withdraw", amount="5.00", time=3)
        r = post(amount="40.00", time=4)
        assert r["alert_codes"] == [300]

    def test_streak_has_no_time_limit(self, post):
        """Unlike 123, rule 300 has no window: far-apart deposits count."""
        post(amount="10.00", time=0)
        post(amount="20.00", time=10_000)
        r = post(amount="30.00", time=1_000_000)
        assert r["alert_codes"] == [300]

    def test_withdrawal_with_both_streaks_active_fires_only_30(self, post):
        for t, amount in enumerate(["10.00", "20.00", "30.00"]):
            post(amount=amount, time=t)
        for t in range(3, 6):
            r = post(type="withdraw", amount="1.00", time=t)
        assert r["alert_codes"] == [30]


class TestDepositWindowTotal:
    """123: total deposited in a 30-second window exceeds 200.

    Documented decisions:
    - Closed interval [t-30, t]: deposits exactly 30s apart DO stack.
    - "Exceeds" is strictly greater: exactly 200.00 does not alert.
    - Withdrawals never contribute to (or reduce) the window total.
    """

    def test_three_rapid_deposits_summing_over_200(self, post):
        post(amount="70.00", time=0)
        post(amount="70.00", time=10)
        r = post(amount="70.00", time=20)
        assert 123 in r["alert_codes"]

    def test_deposits_30_seconds_apart_stack(self, post):
        """Boundary: t=0 and t=30 are both in the window."""
        post(amount="150.00", time=0)
        r = post(amount="60.00", time=30)
        assert 123 in r["alert_codes"]

    def test_total_exactly_200_does_not_alert(self, post):
        """Boundary: 'exceeds' is strict."""
        post(amount="100.00", time=0)
        r = post(amount="100.00", time=10)
        assert 123 not in r["alert_codes"]

    def test_old_deposit_falls_out_of_window(self, post):
        post(amount="150.00", time=0)
        r = post(amount="60.00", time=31)   # first deposit pruned
        assert r["alert"] is False

    def test_withdrawals_do_not_reduce_window_total(self, post):
        post(amount="150.00", time=0)
        w = post(type="withdraw", amount="101.00", time=1)  # strictly over 100
        assert 1100 in w["alert_codes"]  # withdrawal alerts, ...

        r = post(amount="60.00", time=2)
        assert 123 in r["alert_codes"]  # ...yet total stays 210
        assert r["alert_codes"] == [123]  # and nothing else fired

    def test_single_deposit_over_200_alerts(self, post):
        r = post(amount="200.01", time=0)
        assert r["alert_codes"] == [123]

    def test_single_deposit_of_exactly_200_does_not_alert(self, post):
        r = post(amount="200.00", time=0)
        assert r["alert"] is False

    def test_decimal_sum_is_exact_at_boundary(self, post):
        """0.1-style fractions sum exactly: 66.70 + 66.70 + 66.60 == 200."""
        post(amount="66.70", time=0)
        post(amount="66.70", time=1)
        r = post(amount="66.60", time=2)
        assert 123 not in r["alert_codes"]

    def test_one_penny_over_200_alerts(self, post):
        post(amount="100.00", time=0)
        r = post(amount="100.01", time=1)
        assert 123 in r["alert_codes"]

    def test_window_slides_dropping_only_expired_deposits(self, post):
        """At t=40 the window is [10, 40]: t=0 drops, t=10 and t=20 stay."""
        post(amount="100.00", time=0)
        post(amount="100.00", time=10)
        post(amount="1.00", time=20)   # 201 at t=20 — fires (irrelevant here)
        r = post(amount="99.00", time=40)
        assert 123 not in r["alert_codes"]  # 100 + 1 + 99 == 200
        r = post(amount="0.01", time=40)
        assert 123 in r["alert_codes"]      # 200.01

    def test_withdrawal_never_fires_123(self, post):
        """Even while the window total exceeds 200, 123 only fires on
        the deposit itself — a withdrawal is not deposit velocity."""
        post(amount="250.00", time=0)
        r = post(type="withdraw", amount="1.00", time=1)
        assert r["alert"] is False

    def test_window_keeps_firing_while_total_stays_over_200(self, post):
        post(amount="210.00", time=0)
        r = post(amount="1.00", time=30)
        assert r["alert_codes"] == [123]


class TestMultiFireAndIsolation:
    """Interaction and per-user isolation."""

    def test_single_event_fires_multiple_codes_in_fixed_order(self, post):
        """Third increasing deposit that also exceeds the window total:
        both 300 and 123 fire, in rule-evaluation order."""
        post(amount="90.00", time=0)
        post(amount="95.00", time=1)
        r = post(amount="96.00", time=2)   # streak 3 AND window total 281
        assert r["alert_codes"] == [300, 123]

    def test_users_are_isolated(self, post):
        """User 1's withdrawal streak must not bleed into user 2."""
        for t in range(3):
            post(type="withdraw", amount="1.00", time=t, user_id=1)
            # user 1 is now alerting on every withdrawal
        r = post(type="withdraw", amount="1.00", time=99, user_id=2)
        assert r == {"alert": False, "alert_codes": [], "user_id": 2}

    def test_deposit_windows_are_per_user(self, post):
        post(amount="150.00", time=0, user_id=1)
        r = post(amount="150.00", time=1, user_id=2)
        assert r["alert"] is False

    def test_deposit_streaks_are_per_user(self, post):
        """Interleaved increasing deposits across users don't combine."""
        post(amount="10.00", time=0, user_id=1)
        post(amount="20.00", time=1, user_id=2)
        r = post(amount="30.00", time=2, user_id=1)
        assert r["alert"] is False

    def test_four_codes_never_fire_from_one_deposit(self, post):
        """A deposit can only fire 300 and 123; 30 and 1100 are
        withdrawal-only."""
        post(type="withdraw", amount="500.00", time=0)
        post(type="withdraw", amount="500.00", time=1)
        post(type="withdraw", amount="500.00", time=2)
        r = post(amount="500.00", time=3)
        assert r["alert_codes"] == [123]

    def test_user_id_echoed_in_response(self, post):
        r = post(amount="10.00", time=0, user_id=42)
        assert r["user_id"] == 42


class TestIdempotency:
    """A repeated event_id is a retry, not a new event."""

    def test_retried_withdrawal_is_not_counted_twice(self, post):
        post(type="withdraw", amount="1.00", time=0, event_id="a")
        post(type="withdraw", amount="1.00", time=1, event_id="b")
        r = post(type="withdraw", amount="1.00", time=1, event_id="b")  # retry
        assert r["alert"] is False  # a run of two, not three

    def test_retry_returns_the_original_response(self, post):
        first = post(type="withdraw", amount="150.00", time=0, event_id="a")
        retry = post(type="withdraw", amount="150.00", time=0, event_id="a")
        assert retry == first == {"alert": True, "alert_codes": [1100], "user_id": 1}

    def test_retry_after_newer_events_is_not_a_conflict(self, post):
        """Ordering is only checked for new events, so a late retry is
        answered from the cache rather than rejected with 409."""
        post(amount="10.00", time=0, event_id="a")
        post(amount="10.00", time=5, event_id="b")
        r = post(amount="10.00", time=0, event_id="a")
        assert r["alert"] is False

    def test_without_event_id_every_request_counts(self, post):
        for _ in range(3):
            r = post(type="withdraw", amount="1.00", time=0)
        assert r["alert_codes"] == [30]

    def test_event_ids_are_per_user(self, post):
        post(type="withdraw", amount="150.00", time=0, event_id="a", user_id=1)
        r = post(type="withdraw", amount="150.00", time=0, event_id="a", user_id=2)
        assert r == {"alert": True, "alert_codes": [1100], "user_id": 2}

    def test_reused_event_id_with_different_payload_returns_409(self, client, post):
        post(type="withdraw", amount="150.00", time=0, event_id="a")
        r = client.post("/event", json={
            "type": "withdraw", "amount": "151.00", "user_id": 1, "time": 0,
            "event_id": "a",
        })
        assert r.status_code == 409
        [error] = r.json()["detail"]
        assert error["type"] == "event_id_reused"
        assert error["loc"] == ["body", "event_id"]

    def test_retry_with_equivalent_amount_formatting_is_a_retry(self, post):
        """150.0 and 150.00 are the same amount, so this is a retry."""
        first = post(type="withdraw", amount="150.00", time=0, event_id="a")
        assert post(type="withdraw", amount="150.0", time=0, event_id="a") == first

    def test_retry_of_forgotten_id_explains_the_409(self):
        client = TestClient(create_app(Settings(max_remembered_event_ids=1)))

        def send(event_id, time):
            return client.post("/event", json={
                "type": "deposit", "amount": "1.00", "user_id": 1,
                "time": time, "event_id": event_id,
            })

        send("a", 0)
        send("b", 5)                       # "a" is forgotten
        r = send("a", 0)
        assert r.status_code == 409
        [error] = r.json()["detail"]
        assert error["type"] == "out_of_order"
        assert "no longer remembered" in error["msg"]

    def test_out_of_order_without_event_id_has_no_retry_hint(self, client, post):
        post(time=5)
        r = client.post("/event", json={
            "type": "deposit", "amount": "1.00", "user_id": 1, "time": 0,
        })
        assert "remembered" not in r.json()["detail"][0]["msg"]

    def test_retry_is_not_logged_again(self, post, caplog):
        with caplog.at_level(logging.WARNING, logger="alerting.main"):
            post(type="withdraw", amount="150.00", time=0, event_id="a")
            post(type="withdraw", amount="150.00", time=0, event_id="a")
        assert len(caplog.records) == 1


class TestOperational:
    """Logging and health endpoints."""

    def test_alert_is_logged(self, post, caplog):
        with caplog.at_level(logging.WARNING, logger="alerting.main"):
            post(type="withdraw", amount="150.00", time=7, user_id=9)
        [record] = caplog.records
        assert record.getMessage() == "alert"
        assert record.fields == {
            "user_id": 9, "event_id": None, "time": 7, "type": "withdraw",
            "amount": "150.00", "codes": [1100],
        }

    def test_alert_log_renders_as_json(self, post, caplog):
        with caplog.at_level(logging.WARNING, logger="alerting.main"):
            post(type="withdraw", amount="150.00", time=7, user_id=9)
        line = json.loads(JsonFormatter().format(caplog.records[0]))
        assert line["level"] == "WARNING"
        assert line["message"] == "alert"
        assert line["codes"] == [1100]
        assert line["time"] == 7  # event time, distinct from the timestamp
        assert "timestamp" in line
        assert line["amount"] == "150.00"

    def test_no_log_when_nothing_fires(self, post, caplog):
        with caplog.at_level(logging.WARNING, logger="alerting.main"):
            post(amount="1.00")
        assert caplog.records == []

    def test_health(self, client):
        r = client.get("/health")
        assert r.status_code == 200
        assert r.json() == {"status": "ok"}
