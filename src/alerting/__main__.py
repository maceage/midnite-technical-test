"""Server entry point: `python -m alerting` (or the `alerting` script).

Listens on HOST:PORT (default 127.0.0.1:5000, matching the brief's curl
example) with every log line, uvicorn's included, as JSON.

Without ALERTING_API_KEY the endpoint is open, which is fine on the
loopback interface but not on a reachable one: the server refuses to
start that way unless ALERTING_ALLOW_UNAUTHENTICATED=1 says it's
intended.
"""

import ipaddress
import os
import sys
from collections.abc import Mapping

import uvicorn

from alerting.log import LOGGING_CONFIG


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False  # a hostname: assume reachable


def exposure_error(host: str, environ: Mapping[str, str]) -> str | None:
    """Why the server must not start on `host`, or None if it may."""
    if (
        environ.get("ALERTING_API_KEY")
        or _is_loopback(host)
        or environ.get("ALERTING_ALLOW_UNAUTHENTICATED") == "1"
    ):
        return None
    return (
        f"refusing to listen on {host} without ALERTING_API_KEY; set a key, "
        "or ALERTING_ALLOW_UNAUTHENTICATED=1 to run unauthenticated anyway"
    )


def main() -> None:
    host = os.environ.get("HOST", "127.0.0.1")
    if error := exposure_error(host, os.environ):
        sys.exit(error)
    uvicorn.run(
        "alerting.main:app",
        host=host,
        port=int(os.environ.get("PORT", "5000")),
        log_config=LOGGING_CONFIG,
    )


if __name__ == "__main__":
    main()
