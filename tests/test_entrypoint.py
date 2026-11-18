import pytest

from alerting.__main__ import exposure_error


class TestExposureCheck:
    """An open endpoint may only listen on loopback unless opted in."""

    @pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost"])
    def test_loopback_without_key_is_allowed(self, host):
        assert exposure_error(host, {}) is None

    @pytest.mark.parametrize("host", ["0.0.0.0", "10.0.0.5", "api.example.com"])
    def test_reachable_host_without_key_is_refused(self, host):
        error = exposure_error(host, {})
        assert error is not None
        assert "ALERTING_API_KEY" in error

    def test_reachable_host_with_key_is_allowed(self):
        assert exposure_error("0.0.0.0", {"ALERTING_API_KEY": "k"}) is None

    def test_explicit_opt_out_is_allowed(self):
        env = {"ALERTING_ALLOW_UNAUTHENTICATED": "1"}
        assert exposure_error("0.0.0.0", env) is None
