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
        """Two prior withdrawals make this the third: 30 fires alongside 1100."""
        post(type="withdraw", amount="1.00", time=0)
        post(type="withdraw", amount="1.00", time=1)
        r = post(type="withdraw", amount="150.00", time=2)
        assert set(r["alert_codes"]) == {30, 1100}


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

    def test_user_id_echoed_in_response(self, post):
        r = post(amount="10.00", time=0, user_id=42)
        assert r["user_id"] == 42