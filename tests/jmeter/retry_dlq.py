"""Record the shared consumer retry delays, then send malformed Kafka records.

The retry timings use the real backoff in shared.kafka.consumer (1s, then 2s)
with the sleep hook so the schedule is the one production uses. The dead-letter
half publishes invalid envelopes to property.viewed and waits until
analytics-dlq-monitor has stored each one.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from kafka import KafkaProducer

from shared.kafka.consumer import TransientError, process_message
from shared.kafka.envelope import new_event

ROOT = Path(__file__).resolve().parents[2]
RESULTS = Path(__file__).resolve().parent / "results"


def retry_schedule() -> dict:
    event = new_event(
        "property.viewed", source_service="jmeter", actor_id="service:jmeter",
        entity_type="property", entity_id="1", payload={"property_id": 1},
        idempotency_key="property.viewed:retry-demo",
    )
    raw = event.model_dump_json().encode()
    delays: list[float] = []
    attempts = {"n": 0}

    def handler(_event):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise TransientError("database timeout")

    started = time.perf_counter()
    status, _ = process_message("property.viewed", raw, handler, send_to_dlq=None, sleep=lambda seconds: delays.append(seconds) or time.sleep(seconds))
    return {
        "status": status,
        "attempts": attempts["n"],
        "backoff_s": delays,
        "elapsed_s": round(time.perf_counter() - started, 3),
    }


def dead_letters(count: int = 20) -> dict:
    from app.database.connection import get_mongo_db

    db = get_mongo_db()
    before = db.dlq_records.count_documents({"error_code": "ENVELOPE_INVALID"})
    producer = KafkaProducer(bootstrap_servers="127.0.0.1:9091", client_id="dlq-burst")
    for i in range(count):
        producer.send("property.viewed", value=f'{{"event_type":"property.viewed","n":{i}}}'.encode())
    producer.flush()
    producer.close()
    deadline = time.perf_counter() + 30
    stored = 0
    while time.perf_counter() < deadline:
        stored = db.dlq_records.count_documents({"error_code": "ENVELOPE_INVALID"}) - before
        if stored >= count:
            break
        time.sleep(0.3)
    return {"published": count, "stored": stored, "error_code": "ENVELOPE_INVALID"}


def chart(retry: dict, dead: dict, out: Path) -> None:
    width, height = 640, 220
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#161616"/>',
        '<text x="24" y="24" fill="#eee" font-family="system-ui,sans-serif" font-size="14">Retry backoff and dead letters</text>',
    ]
    labels = [f"attempt {i + 1} wait {value:g}s" for i, value in enumerate(retry["backoff_s"])]
    labels.append(f'DLQ stored {dead["stored"]}/{dead["published"]}')
    for index, label in enumerate(labels):
        y = 56 + index * 36
        parts.append(f'<text x="24" y="{y}" fill="#ccc" font-size="14">{label}</text>')
    parts.append("</svg>")
    out.write_text("\n".join(parts))


def main() -> None:
    RESULTS.mkdir(exist_ok=True)
    report = {"retry": retry_schedule(), "dead_letter": dead_letters()}
    (RESULTS / "retry-dlq.json").write_text(json.dumps(report, indent=2) + "\n")
    chart(report["retry"], report["dead_letter"], RESULTS / "retry-dlq.svg")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
