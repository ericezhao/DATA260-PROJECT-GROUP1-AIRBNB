# Analytics performance and scalability

**Owner:** Eric Zhao · **Service:** `analytics-service` on port 8151
**Reproduce:** from the repository root, with MongoDB, Kafka, and the analytics API already running, `./tests/jmeter/run.sh`
**Raw results:** `tests/jmeter/results/` (`ingest.json`, `dashboard.json`, `t100.json`, `kafka-scaling.json`, `retry-dlq.json`, and the `.jtl` files)

The numbers below are the measurements already stored in those files. They are not estimates.

## Machine and workload

The runs used the local macOS development machine, Homebrew JMeter 5.6.3, and `JAVA_HOME` at `/opt/homebrew/opt/openjdk@21`. The API was `http://127.0.0.1:8151`. Kafka's external listener was `127.0.0.1:9091`. JMeter talked only to the analytics API. It did not drive property search or the booking request path.

| Plan | Request | Auth | What one sample does |
|---|---|---|---|
| `tests/jmeter/ingest.jmx` | `POST /api/v1/events/ingest` | service JWT | one `ui.property_viewed` envelope, written to `event_log` |
| `tests/jmeter/dashboard.jmx` | `GET /api/v1/analytics/platform/dashboard` | admin JWT | counts events, logs, dead letters, and Kafka consumer lag |

Thread counts 1, 5, 10, and 20 use 25 loops and a 1-second ramp. The 100-thread run uses 100 loops and a 10-second ramp, so each plan sends 10,000 requests. `run.sh` deletes the `.jtl` first because JMeter appends.

## Ingest

| Threads | Samples | Errors | Throughput (req/s) | p50 (ms) | p95 (ms) | p99 (ms) |
|---|---|---|---|---|---|---|
| 1 | 25 | 0 | 252.53 | 3 | 4 | 17.7 |
| 5 | 125 | 0 | 149.70 | 3 | 4 | 7 |
| 10 | 250 | 0 | 268.24 | 3 | 5 | 8 |
| 20 | 500 | 0 | 506.59 | 4 | 6 | 17 |
| 100 | 10,000 | 0 | 704.67 | 47 | 77 | 104 |

Ingest stays a single MongoDB insert plus the unique idempotency-key check. Throughput rises as more threads keep that insert busy. At 100 threads the tail moves from a few milliseconds to about 100 ms: the process and MongoDB are still accepting every request, but each request waits longer behind the others. Error rate is 0. A duplicate `idempotency_key` is counted as accepted, not as an error, because the event is already stored.

## Platform dashboard

| Threads | Samples | Errors | Throughput (req/s) | p50 (ms) | p95 (ms) | p99 (ms) |
|---|---|---|---|---|---|---|
| 1 | 25 | 0 | 4.26 | 243 | 255 | 263.6 |
| 5 | 125 | 0 | 20.87 | 227 | 242.8 | 259.8 |
| 10 | 250 | 0 | 42.02 | 224.5 | 253 | 268 |
| 20 | 500 | 0 | 79.62 | 189.5 | 285 | 311 |
| 100 | 10,000 | 0 | 68.89 | 1183 | 2382 | 2437 |

The dashboard reads `event_log`, `service_logs`, and `dlq_records` for the window, then asks Kafka for consumer lag. That is a much larger request than one insert, which is why one thread is already near 250 ms. Up to 20 threads, throughput climbs and the median stays under 250 ms. At 100 threads, throughput falls from 79.62 to 68.89 req/s and the median jumps past a second. The API is saturated: more threads add queueing instead of more completed work. This is the bottleneck for a live demo of the platform page. Ingest is not.

## Kafka consumers: one versus three

`tests/jmeter/kafka_scaling.py` creates topic `scale.bench` with 3 partitions and publishes 20,000 records to each partition (60,000 total). The rate is how fast the group drains the backlog after the consumers have joined. It is not an HTTP request rate.

| Consumers in one group | Read | Join (s) | Drain (s) | Messages/s |
|---|---|---|---|---|
| 1 | 60,000 | 0.558 | 0.310 | 193,254.7 |
| 3 | 60,000 | 0.544 | 0.107 | 559,501.6 |

Three consumers finish the same backlog in about a third of the drain time because each owns one partition. One consumer has to read all three. The publish step sets `partition = i % 3`. A key hash on this run left a partition empty, so the three-consumer case was not a fair split until the partition was set explicitly. The clock excludes the join wait. A first poll that both joins and reads would make the rate look higher than the drain alone.

The analytics service uses the same idea in production topics: group `analytics-ingest` reads every domain topic, and group `analytics-dlq-monitor` reads every `*.dlq` topic. Adding consumers only helps while there is more than one partition with data.

## Retry and dead letter

`tests/jmeter/retry_dlq.py` records the worker policy and a dead-letter write:

| Check | Result |
|---|---|
| Transient retry | 3 attempts, backoff 1 s then 2 s, elapsed 3.007 s, status ok |
| Dead letter | 20 published, 20 stored, error code `ENVELOPE_INVALID` |

A handler that raises a transient error waits 1 second, retries, waits 2 seconds, then publishes the original message to the topic's `.dlq`. The offset is committed after the handler succeeds or the dead-letter publish succeeds, so a restart does not insert a second `event_log` row for the same `idempotency_key`.

## What the demonstration uses

The live demo uses this same local stack: analytics API on 8151, MongoDB `airbnb_group1`, Kafka on 9091. The ingest path is the one that still has headroom at 100 threads (704.67 req/s, 0 errors). The platform dashboard is the path that queues (68.89 req/s, p50 1183 ms). Kafka evidence for scaling is the 1-consumer versus 3-consumer drain of `scale.bench`, not a fourth HTTP configuration.

Property-search cache numbers and a semantic-cache comparison are separate experiments. They are not produced by `run.sh` and are not reported here.
