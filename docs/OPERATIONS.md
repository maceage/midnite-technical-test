# Operations Guide

How to run the alerting service beyond the brief's local curl example.
The brief's behaviour and design decisions are in the
[README](../README.md); this covers the production extras.

## Starting the service

`python -m alerting` (or the `alerting` script) is the **only supported
way to start it**. It configures JSON logging and refuses to listen on a
non-loopback address without an API key. Starting uvicorn directly
(`uvicorn alerting.main:app`) skips both checks: logs are plain text, and
nothing stops you exposing an open endpoint.

Run **exactly one process, on one host (one replica)**. All state is in
that process's memory:

- **Workers on one host:** at startup the app takes an exclusive OS lock on
  `ALERTING_LOCK_FILE`. A second process using the same file waits up to
  five seconds (Windows releases a crashed process's lock shortly after it
  exits), then fails to start. With `uvicorn --workers 2`, uvicorn stops the
  whole server. Separate instances on one host need different lock files.
- **Replicas on different hosts or containers:** the lock can't see across
  machines, and each container has its own temp folder. Two replicas would
  each hold separate state and silently miss alerts. Nothing prevents this,
  so deploy one replica.

## Configuration

All optional, read from the environment at startup. An invalid value
stops startup with an error naming the variable.

| Variable | Default | Meaning |
|---|---|---|
| `HOST`, `PORT` | `127.0.0.1`, `5000` | Listen address |
| `ALERTING_API_KEY` | unset | If set, `POST /event` and `/metrics` require a matching `X-API-Key` header (401 otherwise), and API docs are not served. Unset leaves them open, with a startup warning |
| `ALERTING_ALLOW_UNAUTHENTICATED` | unset | Without an API key, `python -m alerting` only listens on loopback; set to `1` to listen elsewhere anyway |
| `ALERTING_LOCK_FILE` | `<tmp>/midnite-alerting.lock` | Single-process lock file; must be in a writable folder |
| `ALERTING_MAX_TRACKED_USERS` | 100,000 | Users held in memory |
| `ALERTING_MAX_WINDOW_DEPOSITS` | 1,000 | Deposits one user may have in a 30-second window (429 beyond) |
| `ALERTING_MAX_REMEMBERED_EVENT_IDS` | 1,000 | Recent `event_id`s remembered per user |
| `ALERTING_MAX_STORED_ITEMS` | 1,000,000 | Deposits plus remembered ids across all users |

Rule thresholds (100, 200, 3, 30 seconds) are business rules, so they are
fixed in `constants.py` rather than configurable.

## Retries with `event_id`

The brief's payload has no id, so a client retrying after a timeout would
have its event counted twice — enough to fire code 30 falsely. An event
may carry an optional `event_id` (1–64 characters):

```bash
curl -XPOST http://127.0.0.1:5000/event -H 'Content-Type: application/json' \
  -d '{"type": "withdraw", "amount": "150.00", "user_id": 1, "time": 5, "event_id": "abc-123"}'
```

- A repeat of one of the user's last 1,000 ids returns the original response and changes nothing.
- The same id with a *different* type, time or amount gets 409: that's a client bug, not a retry. Amounts compare by value, so `150.0` and `150.00` match.
- An id older than that is forgotten. A retry of it is processed as a new event and usually rejected as out of order; the 409 message says so.

## Error responses

Every rejection uses FastAPI's 422 format, `{"detail": [{"type", "loc",
"msg"}]}`, so clients parse one structure. Rejected events never change
state.

| Status | `type` | When |
|---|---|---|
| 422 | Pydantic's (e.g. `greater_than`) | Malformed JSON or schema violation |
| 401 | `invalid_api_key` | Missing or wrong `X-API-Key` (only when a key is configured) |
| 409 | `out_of_order` | `time` earlier than the user's previous event |
| 409 | `event_id_reused` | Known `event_id` with a different payload |
| 429 | `window_full` | Deposit beyond the window cap; `ctx.retry_at` gives the event time when a slot frees, and `Retry-After` the same in seconds |

## Memory

Per-user caps alone don't bound memory, because they multiply by the
number of users (100,000 users × 2,000 items is 200 million items, tens
of GB at the rate measured below). The store also
enforces a total of 1,000,000 deposits plus remembered ids across all
users. With every default limit full and every item at its largest,
state measures **401 MiB** (`scripts/measure_memory.py`);
`tests/test_memory.py` fails if a change pushes that estimate past
450 MiB.

Over either the user or item limit, the least recently active users are
evicted, and each eviction is logged and counted. An evicted user's
streaks, window and remembered ids are lost, so their next event starts
fresh and a late retry would count again — a small loss of alert recall
traded for bounded memory.

## Observability

- **Logs:** one JSON object per line on stderr, uvicorn's included. Each alert is logged at WARNING with user_id, event_id, time, type, amount and codes. Amounts are included deliberately: an alert can't be investigated without them, and no personal details are logged.
- **`GET /metrics`:** Prometheus text format. Counts `/event` responses by status (401s and 422s included), alert codes fired and evictions by limit, and reports tracked users and stored items. Protected by the API key when one is set.
- **`GET /health`:** `{"status": "ok"}`, always open.
