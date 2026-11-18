"""FastAPI application exposing POST /event.

Glue only: parse (Pydantic), mutate state, evaluate rules, respond.
No business logic lives here by design.

Run with: uvicorn alerting.main:app --port 5000
(the module exposes an instance configured from the environment; tests
build their own with the factory)
"""

import logging
from importlib.metadata import version

from fastapi import FastAPI, HTTPException, status

from alerting.config import Settings
from alerting.constants import AlertCode
from alerting.log import configure_logging
from alerting.models import Event, EventResponse
from alerting.rules import evaluate
from alerting.state import (
    OutOfOrderEventError,
    RememberedEvent,
    StateStore,
    WindowFullError,
)

logger = logging.getLogger(__name__)


def _response(user_id: int, codes: list[AlertCode]) -> EventResponse:
    return EventResponse(alert=bool(codes), alert_codes=codes, user_id=user_id)


def _error(
    status_code: int,
    type_: str,
    field: str,
    msg: str,
    headers: dict[str, str] | None = None,
) -> HTTPException:
    """An error in the same shape as FastAPI's 422s, so clients parse one
    format: {"detail": [{"type", "loc", "msg"}]}."""
    detail = [{"type": type_, "loc": ["body", field], "msg": msg}]
    return HTTPException(status_code, detail, headers=headers)


def create_app(settings: Settings | None = None) -> FastAPI:
    """App factory: each app gets its own store, so tests are isolated."""

    store = StateStore(settings)

    app = FastAPI(
        title="Midnite Event Alerting", version=version("midnite-alerting")
    )

    @app.post("/event", response_model=EventResponse)
    async def process_event(event: Event) -> EventResponse:
        state = store.get_or_create(event.user_id)

        # A repeated event_id is a client retry: answer as before and
        # leave state alone, so the event is not counted twice. The same
        # id with a different payload is a client bug, not a retry.
        if event.event_id is not None:
            previous = state.recall(event.event_id)
            if previous is not None:
                if not previous.matches(event.type, event.time, event.amount):
                    raise _error(
                        status.HTTP_409_CONFLICT,
                        "event_id_reused",
                        "event_id",
                        f"event_id {event.event_id!r} was already used for "
                        "a different event",
                    )
                return _response(event.user_id, list(previous.codes))

        # Mutate first, then evaluate — rules read post-update state.
        try:
            state.observe(event.type, event.time, event.amount)
        except OutOfOrderEventError as exc:
            raise _error(
                status.HTTP_409_CONFLICT, "out_of_order", "time", str(exc)
            ) from exc
        except WindowFullError as exc:
            store.account(event.user_id)  # the cap check pruned the window
            # Event time is assumed to be in seconds, as the brief's
            # "30-second window" implies.
            raise _error(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "window_full",
                "amount",
                str(exc),
                headers={"Retry-After": str(exc.retry_after)},
            ) from exc

        codes = evaluate(event, state)
        if event.event_id is not None:
            state.remember(
                event.event_id,
                RememberedEvent(event.type, event.time, event.amount, tuple(codes)),
            )
        store.account(event.user_id)
        if codes:
            # The response alone is not a durable record of an alert.
            logger.warning(
                "alert",
                extra={
                    "fields": {
                        "user_id": event.user_id,
                        "event_id": event.event_id,
                        "time": event.time,
                        "type": str(event.type),
                        "amount": str(event.amount),
                        "codes": [int(c) for c in codes],
                    }
                },
            )

        return _response(event.user_id, codes)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


configure_logging()
app = create_app(Settings.from_env())
