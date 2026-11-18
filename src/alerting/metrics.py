"""Minimal Prometheus-format metrics, without a client-library dependency.

Counters only ever increase within a process; gauges are read from the
store when /metrics is scraped.
"""

from collections import Counter


class Metrics:
    def __init__(self) -> None:
        #: POST /event responses by HTTP status, including 401s and 422s.
        self.event_responses: Counter[int] = Counter()
        #: Alert codes fired (a retry's cached codes are not counted again).
        self.alerts: Counter[int] = Counter()

    def render(
        self, evictions: Counter[str], tracked_users: int, stored_items: int
    ) -> str:
        lines = [
            "# HELP alerting_event_responses_total POST /event responses by status.",
            "# TYPE alerting_event_responses_total counter",
            *(
                f'alerting_event_responses_total{{status="{status}"}} {n}'
                for status, n in sorted(self.event_responses.items())
            ),
            "# HELP alerting_alerts_total Alert codes fired.",
            "# TYPE alerting_alerts_total counter",
            *(
                f'alerting_alerts_total{{code="{code}"}} {n}'
                for code, n in sorted(self.alerts.items())
            ),
            "# HELP alerting_evictions_total Users evicted from memory, by limit.",
            "# TYPE alerting_evictions_total counter",
            *(
                f'alerting_evictions_total{{reason="{reason}"}} {n}'
                for reason, n in sorted(evictions.items())
            ),
            "# HELP alerting_tracked_users Users currently held in memory.",
            "# TYPE alerting_tracked_users gauge",
            f"alerting_tracked_users {tracked_users}",
            "# HELP alerting_stored_items Deposits plus remembered event_ids held.",
            "# TYPE alerting_stored_items gauge",
            f"alerting_stored_items {stored_items}",
        ]
        return "\n".join(lines) + "\n"
