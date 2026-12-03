# Analytics & Observability Service

**Owner:** Eric Zhao
**Port:** 8151 (env `ANALYTICS_SERVICE_PORT`)
**Swagger:** http://localhost:8151/docs
**Store:** MongoDB `event_log`, `service_logs`, `dlq_records`, `rollups`, `analytics_processed_events`
**Consumes:** every domain topic (`analytics-ingest`) and every `*.dlq` topic (`analytics-dlq-monitor`)

Dashboards are computed from stored events. They do not return hard-coded sample numbers.

Schema, indexes, and sample documents: [`docs/schema/analytics-service.md`](../../docs/schema/analytics-service.md).
Load, Kafka scaling, and retry measurements: [`docs/analytics-performance.md`](../../docs/analytics-performance.md).

## Run

```bash
./scripts/start-service.sh analytics-service          # API, from the repository root
cd backend/analytics-service                          # consumers, separate process
PYTHONPATH=.:../.. ../../.venv/bin/python -m app.workers
```

## Test

```bash
./scripts/run-tests.sh analytics-service
```

## HTTP API

All routes are under `/api/v1` and use the shared `{data, meta}` envelope.

| Method | Path | Who |
|---|---|---|
| POST | `/events/ingest` | Any signed-in user or a service token. 202. Max 100 events. |
| GET | `/analytics/properties/top` | Guest, host, admin. `revenue` is admin only. |
| GET | `/analytics/funnel` | Host (own listings) or admin. |
| GET | `/analytics/geo` | Host or admin. Host bookings/revenue are scoped to their listings. |
| GET | `/analytics/host/dashboard` | Host |
| GET | `/analytics/guest/dashboard` | Guest |
| GET | `/analytics/platform/dashboard` | Admin. Includes Kafka consumer lag when the broker is up. |
| GET | `/analytics/ai/dashboard` | Admin. precision@10 and recall@10 come from `benchmark_runs` when that collection has a run. |
| GET | `/analytics/traces/{trace_id}` | Admin |

Browser tokens may ingest only `ui.*` events, and `actor_id` must match the token. The React page buffers those events and flushes every 10 seconds or 20 events. A service token may ingest domain events (`booking.requested`, and the rest) and `log.*` service logs.

## Fields read from other services

Missing fields are skipped. They are not filled in with sample values.

| Event | Payload fields used |
|---|---|
| `property.created` / `property.updated` | `property_id`, `host_id`, `city`, `property_type`, `nightly_price`, `capacity`, `status`. Updates also carry `version`, `changed_fields`, and new `nightly_price`, `status`, or `amenities` only when those changed. `title` is not on the event. |
| `property.viewed` / `property.saved` / `property.unsaved` | `property_id`, plus `guest_id`. A view may also include `check_in`, `check_out`, and `source`. |
| `availability.updated` | `property_id`, `availability_version`, `cause`, `reservation_id` for booking causes, `unavailable_ranges` of `{start_date, end_date}` with an exclusive end. Occupancy treats dates in those ranges that are not an approved stay as host blocks. |
| `booking.pending` | `price_breakdown.total` is the reservation's revenue. `booking.approved` carries `reservation_id`, `property_id`, `guest_id`, `host_id`, `check_in`, `check_out`, and no price. |
| `booking.cancelled` | `cancelled_by` |
| `review.created` | `property_id`, `rating` |
| `message.sent` | `thread_id`, `sender_id`, `receiver_id`, `is_first_guest_message`, `reply_to_guest_message_at` |
| AI topics | `task_id`, `confidence`, `consensus`, `decision`, `disagreement.size`, `challenges`, `vote.choice` |

`analytics-ingest` also stores `trace_id`, `event_type`, `service`, `timestamp`, `latency_ms` (from the payload when present), `status` and the Kafka partition/offset.

## Layout

| Folder | Put here |
|---|---|
| `app/routes/` | FastAPI routers |
| `app/schemas/` | Pydantic response models |
| `app/services/` | Ingest, queries and dashboard math |
| `app/store.py` | MongoDB and in-memory stores |
| `app/workers/` | Kafka consumers |
| `tests/` | pytest, using the in-memory store |
