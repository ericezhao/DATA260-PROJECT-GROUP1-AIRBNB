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

Thread counts 1, 5, 10, and 20 use 25 loops and a 1-second ramp. The 100-thread run uses 100 loops, so each plan sends 10,000 requests. The dashboard ramps for 10 seconds. Ingest ramps for 30 seconds; a 10-second ramp opened sockets faster than the machine could recycle local ports and part of that run failed in the client before it reached the API. `run.sh` deletes the `.jtl` first because JMeter appends. Tokens last 180 minutes because the 100-thread dashboard runs longer than the 30-minute default.

## Ingest

| Threads | Samples | Errors | Throughput (req/s) | p50 (ms) | p95 (ms) | p99 (ms) |
|---|---|---|---|---|---|---|
| 1 | 25 | 0 | 141.24 | 6 | 9.8 | 26.7 |
| 5 | 125 | 0 | 140.45 | 5 | 7 | 10 |
| 10 | 250 | 0 | 258.53 | 4 | 6 | 7 |
| 20 | 500 | 0 | 495.05 | 7 | 11 | 16 |
| 100 | 10,000 | 0 | 333.08 | 4 | 6 | 7 |

Ingest stays a single MongoDB insert plus the unique idempotency-key check. Throughput rises from 1 thread to 20. The 100-thread row is lower, at 333.08 req/s, because that run used a 30-second ramp and the clock includes the ramp. The server still accepted every request: p50 stayed at 4 ms and the error count is 0. A duplicate `idempotency_key` is counted as accepted, not as an error, because the event is already stored.

## Platform dashboard

| Threads | Samples | Errors | Throughput (req/s) | p50 (ms) | p95 (ms) | p99 (ms) |
|---|---|---|---|---|---|---|
| 1 | 25 | 0 | 1.56 | 647 | 775.2 | 856.6 |
| 5 | 125 | 0 | 5.16 | 954 | 1215.4 | 1307.3 |
| 10 | 250 | 0 | 4.96 | 2063.5 | 2282.6 | 2592.2 |
| 20 | 500 | 0 | 4.33 | 4636 | 5987.1 | 7627.7 |
| 100 | 10,000 | 0 | 5.66 | 21435.5 | 34948.4 | 38605.2 |

The dashboard reads `event_log`, `service_logs`, and `dlq_records` for the window, then asks Kafka for consumer lag. That is a much larger request than one insert. One thread is already 647 ms. More threads do not raise throughput: it stays around 4 to 6 req/s while the median grows from under a second to 21 seconds at 100 threads. The calls queue behind each other. This re-run found about 12,000 documents already in `event_log`, so these dashboard numbers are slower than the earlier run on a smaller log. Error count is 0. This is the bottleneck for a live demo of the platform page. Ingest is not.

## Kafka consumers: one versus three

`tests/jmeter/kafka_scaling.py` creates topic `scale.bench` with 3 partitions and publishes 20,000 records to each partition (60,000 total). The rate is how fast the group drains the backlog after the consumers have joined. It is not an HTTP request rate.

| Consumers in one group | Read | Join (s) | Drain (s) | Messages/s |
|---|---|---|---|---|
| 1 | 60,000 | 0.465 | 0.318 | 188,973.2 |
| 3 | 60,000 | 0.567 | 0.105 | 573,007.8 |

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

The live demo uses this same local stack: analytics API on 8151, MongoDB `airbnb_group1`, Kafka on 9091. Ingest at 100 threads still has headroom (333.08 req/s, p50 4 ms, 0 errors). The platform dashboard is the path that queues (5.66 req/s, p50 21.4 s). Kafka evidence for scaling is the 1-consumer versus 3-consumer drain of `scale.bench`. The recommendation comparison is the separate 10,000-listing table below.

## Recommendation configurations

Angela's benchmark is `backend/ai-service/tools/benchmark_recommendations.py`. The cache is her Redis recommendation cache. These four runs used the same guest request, repeated 50 times, one worker, and a 10,000-listing pool (`tests/jmeter/ai-config/pool-10000.json`). The broker and the shared producer accept a record up to 4 MB, which is what lets the worker publish that snapshot on `ai.parsed`.

B and B+S run in-process. B+S+K and B+S+K+Other use the AI API on port 8141 and the recommendation worker with `AI_RECOMMENDATION_CACHE_ENABLED=true`. Each cached run started cold: one miss, then 49 hits. The miss column is that single request, not a median of many misses.

| Configuration | What it adds | req/s | p50 (ms) | Miss (ms) | Hit p50 (ms) |
|---|---|---|---|---|---|
| B | debate, no cache | 3.76 | 263.21 | — | — |
| B+S | Redis recommendation cache | 143.42 | 0.94 | 290.73 | 0.94 |
| B+S+K | same cache, Kafka, HTTP polling every 100 ms | 5.93 | 128.15 | 2138.41 | 128.14 |
| B+S+K+Other | Kafka result delivered over WebSocket | 1.64 | 539.85 | 3892.90 | 539.61 |

On 10,000 listings the uncached debate takes about 263 ms. A cache hit drops that to 0.94 ms, so B+S is much faster than B. Putting the same cached result behind Kafka adds a round trip: a hit is 128 ms with HTTP polling and 540 ms over the WebSocket. Raw JSON is `tests/jmeter/results/config-10000-B.json`, `config-10000-B+S.json`, `config-10000-B+S+K.json`, and `config-10000-B+S+K+Other.json`.
