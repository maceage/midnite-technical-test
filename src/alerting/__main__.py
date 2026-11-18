"""Server entry point: `python -m alerting` (or the `alerting` script).

Listens on HOST:PORT (default 127.0.0.1:5000, matching the brief's curl
example) with every log line, uvicorn's included, as JSON.
"""

import os

import uvicorn

from alerting.log import LOGGING_CONFIG


def main() -> None:
    uvicorn.run(
        "alerting.main:app",
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "5000")),
        log_config=LOGGING_CONFIG,
    )


if __name__ == "__main__":
    main()
