"""FastAPI application exposing POST /event.

Parse (Pydantic), mutate state, evaluate rules, respond. The alert
rules live in rules.py and state changes in state.py; this module adds
the request-level concerns around them: event_id retries, mapping
state errors to HTTP responses, auth, alert logging and metrics.

Run with: python -m alerting   (JSON logs; see __main__.py)
(the module exposes an instance configured from the environment; tests
build their own with the factory)
"""

import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.metadata import version
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response, status
from fastapi.responses import PlainTextResponse
from starlette.middleware.base import RequestResponseEndpoint

from alerting.config import Settings
from alerting.constants import AlertCode
from alerting.lock import STARTUP_WAIT_SECONDS, ProcessLock
from alerting.metrics import Metrics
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
    loc: list[str],
    msg: str,
    headers: dict[str, str] | None = None,
    ctx: dict[str, int] | None = None,
) -> HTTPException:
    """An error in the same shape as FastAPI's 422s, so clients parse one
    format: {"detail": [{"type", "loc", "msg", "ctx"?}]}."""
    detail: list[dict[str, object]] = [{"type": type_, "loc": loc, "msg": msg}]
    if ctx is not None:
        detail[0]["ctx"] = ctx
    return HTTPException(status_code, detail, headers=headers)


def create_app(settings: Settings | None = None) -> FastAPI:
    """App factory: each app gets its own store, so tests are isolated."""

    settings = settings or Settings()
    store = StateStore(settings)
    metrics = Metrics()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        lock = ProcessLock(settings.lock_file)
        if not lock.acquire(wait=STARTUP_WAIT_SECONDS):
            # Fail startup: a second worker would hold a separate copy of
            # the state and silently miss alerts.
            raise RuntimeError(
                f"another process holds {settings.lock_file}; state is held "
                "in memory, so run a single worker (no --workers N)"
            )
        # Logged at startup, after the entry point has configured logging.
        if settings.api_key is None:
            logger.warning("ALERTING_API_KEY is not set: /event is unauthenticated")
        try:
            yield
        finally:
            lock.release()

    # With a key configured the service is meant to be protected, so
    # don't publish its schema and docs to unauthenticated callers.
    docs = settings.api_key is None
    app = FastAPI(
        title="Midnite Event Alerting",
        version=version("midnite-alerting"),
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )

    async def require_api_key(
        x_api_key: Annotated[str | None, Header()] = None,
    ) -> None:
        expected = settings.api_key
        if expected is None:
            return
        # compare_digest: constant time, so the key can't be guessed by timing.
        if x_api_key is None or not secrets.compare_digest(
            x_api_key.encode(), expected.encode()
        ):
            raise _error(
                status.HTTP_401_UNAUTHORIZED,
                "invalid_api_key",
                ["header", "x-api-key"],
                "missing or invalid X-API-Key header",
            )

    @app.post(
        "/event",
        response_model=EventResponse,
        dependencies=[Depends(require_api_key)],
    )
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
                        ["body", "event_id"],
                        f"event_id {event.event_id!r} was already used for "
                        "a different event",
                    )
                return _response(event.user_id, list(previous.codes))

        # Mutate first, then evaluate — rules read post-update state.
        try:
            state.observe(event.type, event.time, event.amount)
        except OutOfOrderEventError as exc:
            msg = str(exc)
            if event.event_id is not None:
                # Only recent ids are remembered, so a very late retry
                # looks like a new, out-of-order event.
                msg += (
                    "; if this is a retry, its event_id is no longer "
                    "remembered and the event cannot be replayed"
                )
            raise _error(
                status.HTTP_409_CONFLICT, "out_of_order", ["body", "time"], msg
            ) from exc
        except WindowFullError as exc:
            store.account(event.user_id)  # the cap check pruned the window
            # ctx.retry_at is in event time, so it is right whatever unit
            # `time` uses; the Retry-After header assumes seconds, as the
            # brief's "30-second window" implies.
            raise _error(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "window_full",
                ["body", "amount"],
                str(exc),
                headers={"Retry-After": str(exc.retry_after)},
                ctx={"retry_at": event.time + exc.retry_after},
            ) from exc

        codes = evaluate(event, state)
        if event.event_id is not None:
            state.remember(
                event.event_id,
                RememberedEvent(event.type, event.time, event.amount, tuple(codes)),
            )
        store.account(event.user_id)
        metrics.alerts.update(int(c) for c in codes)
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

    @app.middleware("http")
    async def count_event_responses(
        request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        # Middleware sees every outcome, including 401s and 422s raised
        # before the handler runs.
        response = await call_next(request)
        if request.url.path == "/event" and request.method == "POST":
            metrics.event_responses[response.status_code] += 1
        return response

    @app.get(
        "/metrics",
        response_class=PlainTextResponse,
        dependencies=[Depends(require_api_key)],
    )
    async def prometheus_metrics() -> str:
        return metrics.render(store.evictions, len(store), store.stored_items)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app(Settings.from_env())
