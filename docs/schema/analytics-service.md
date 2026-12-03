# Analytics service data store

**Owner:** Eric Zhao · **Store:** MongoDB database `airbnb_group1`
**Creation script:** [`database/mongodb/02_analytics.js`](../../database/mongodb/02_analytics.js)
**Writers:** only `analytics-service` (HTTP ingest and the Kafka workers). Other services do not write these collections. Dashboard numbers are computed from the stored events when a page is opened. They are not copied from a sample chart.

## Why MongoDB

Analytics keeps the original event, not a row that has to match every future payload. A `property.viewed` event, a `booking.pending` price breakdown, and an AI debate vote do not share one column set. MongoDB stores that payload as a document, and the indexes below cover the lookups the dashboards actually run: one trace in time order, one event type inside a window, and one idempotency key so a Kafka retry does not insert the event twice. MySQL stays with the services that need transactions (users, listings, reservations).

Duplicate protection for ingested and consumed events is the unique `event_log.idempotency_key` (and the same key on `service_logs`). `analytics_processed_events` is created and indexed so a consumer group can record a processed key, but the current worker commits the Kafka offset after the event is stored and relies on the unique key. `rollups` is created and indexed for a pre-aggregated daily document. The dashboards do not read it. Both collections stay empty until a later change writes them.

## Schema diagram

```mermaid
erDiagram
    EVENT_LOG {
        string event_id
        string event_type
        int schema_version
        string trace_id
        datetime timestamp
        string source_service
        string actor_id
        object entity
        string idempotency_key UK
        object payload
        string service
        int latency_ms "nullable"
        string status "ok or error"
        object error "nullable"
        string origin "ingest or kafka"
        object kafka "partition and offset, nullable"
    }
    SERVICE_LOGS {
        string event_id
        string event_type "log.*"
        string trace_id
        datetime timestamp
        string idempotency_key UK
        object payload
        int latency_ms "nullable"
        string status
        object error "nullable"
    }
    DLQ_RECORDS {
        string idempotency_key UK
        string original_topic
        int partition
        long offset
        string trace_id "nullable"
        string error_code
        string failure_reason
        int attempts
        datetime failed_at
        string consumer_group "nullable"
        string raw_message
    }
    ROLLUPS {
        string rollup_key UK
    }
    ANALYTICS_PROCESSED_EVENTS {
        string consumer_group
        string idempotency_key
    }
```

`entity` is `{entity_type, entity_id}`. `kafka` is `{topic, partition, offset}` when the row came from a consumer. A `log.*` event is stored in `service_logs` instead of `event_log`. A dead-letter message is stored in `dlq_records` even when the body is not valid JSON.

## Indexes

| Collection | Index | Keys | Serves |
|---|---|---|---|
| event_log | `trace_timestamp` | trace_id, timestamp | `GET /analytics/traces/{trace_id}` |
| event_log | `type_timestamp` | event_type, timestamp | dashboard windows (funnel, host, guest, platform, AI) |
| event_log | `uniq_idempotency_key` (unique) | idempotency_key | one stored event per key on retry |
| service_logs | `trace_timestamp` | trace_id, timestamp | the same trace timeline |
| service_logs | `uniq_idempotency_key` (unique) | idempotency_key | one stored log per key |
| dlq_records | `failed_at` | failed_at | platform dead-letter count in the last N minutes |
| dlq_records | `uniq_dlq_offset` (unique) | original_topic, partition, offset | one dead-letter row per Kafka record |
| rollups | `uniq_rollup_key` (unique) | rollup_key | reserved for a daily aggregate |
| analytics_processed_events | `uniq_consumer_group_idempotency_key` (unique) | consumer_group, idempotency_key | reserved for an explicit processed-key table |

The service creates the same indexes on startup, so a volume that was created before `02_analytics.js` still gets them.

## Sample documents

These are the documents the writers insert. Values are representative, not a dump of one local database.

`event_log` (from `booking.approved`):

```json
{
  "event_id": "3c1f0a2e-6b4d-4e8a-9c6f-2d5b8e1a0c47",
  "event_type": "booking.approved",
  "schema_version": 1,
  "trace_id": "7f3c9a2e-1b4d-4e8a-9c6f-2d5b8e1a0c47",
  "timestamp": "2026-11-18T18:42:10Z",
  "source_service": "booking-service",
  "actor_id": "host:504",
  "entity": {"entity_type": "reservation", "entity_id": "res-1001"},
  "idempotency_key": "booking.approved:res-1001",
  "payload": {
    "reservation_id": "res-1001",
    "property_id": "prop-2001",
    "guest_id": "guest:1003",
    "host_id": "host:504",
    "check_in": "2026-12-01",
    "check_out": "2026-12-03"
  },
  "service": "booking-service",
  "latency_ms": 42,
  "status": "ok",
  "error": null,
  "origin": "kafka",
  "kafka": {"topic": "booking.approved", "partition": 0, "offset": 18}
}
```

`service_logs` (a `log.*` ingest):

```json
{
  "event_type": "log.http",
  "trace_id": "7f3c9a2e-1b4d-4e8a-9c6f-2d5b8e1a0c47",
  "timestamp": "2026-11-18T18:42:11Z",
  "idempotency_key": "log.http:7f3c9a2e:1",
  "service": "booking-service",
  "latency_ms": 18,
  "status": "ok",
  "error": null,
  "payload": {"route": "POST /api/v1/bookings/approve", "status_code": 200}
}
```

`dlq_records`:

```json
{
  "idempotency_key": "dlq:booking.approved:0:44",
  "original_topic": "booking.approved",
  "partition": 0,
  "offset": 44,
  "trace_id": "7f3c9a2e-1b4d-4e8a-9c6f-2d5b8e1a0c47",
  "error_code": "ENVELOPE_INVALID",
  "failure_reason": "event_type does not match topic",
  "attempts": 1,
  "failed_at": "2026-11-18T18:45:02Z",
  "consumer_group": "analytics-ingest",
  "raw_message": "{...original bytes...}"
}
```
