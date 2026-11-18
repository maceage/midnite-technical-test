"""FastAPI application exposing POST /event.

Glue only: parse (Pydantic), mutate state, evaluate rules, respond.
No business logic lives here by design.

Run with: uvicorn alerting.main:app --port 5000
(the app module exposes a pre-built instance; use the factory in tests)
"""

import logging
from importlib.metadata import version

from fastapi import FastAPI, HTTPException, status

from alerting.models import Event, EventResponse
from alerting.rules import evaluate
from alerting.state import OutOfOrderEventError, StateStore

logger = logging.getLogger(__name__)


def create_app(store: StateStore) -> FastAPI:
    """App factory: exists so tests can construct an isolated app."""

    app = FastAPI(
        title="Midnite Event Alerting", version=version("midnite-alerting")
    )

    @app.post("/event", response_model=EventResponse)
    async def process_event(event: Event) -> EventResponse:
        state = store.get_or_create(event.user_id)

        # Mutate first, then evaluate — rules read post-update state.
        try:
            state.observe(event.type, event.time, event.amount)
        except OutOfOrderEventError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc

        codes = evaluate(event, state)
        if codes:
            # The response alone is not a durable record of an alert.
            logger.warning(
                "alert user_id=%d time=%d type=%s amount=%s codes=%s",
                event.user_id,
                event.time,
                event.type,
                event.amount,
                [int(c) for c in codes],
            )

        return EventResponse(
            alert=bool(codes),
            alert_codes=codes,
            user_id=event.user_id,
        )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app(StateStore())
