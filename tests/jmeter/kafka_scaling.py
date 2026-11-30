"""Compare one Kafka consumer with a three-member consumer group.

The topic has three partitions. One consumer owns all of them. Three consumers
in one group own one partition each and read the same backlog. The clock starts
when the processes start and stops when every published record has been read.
"""
from __future__ import annotations

import json
import multiprocessing as mp
import sys
import time
from pathlib import Path

from kafka import KafkaConsumer, KafkaProducer

BOOTSTRAP = "127.0.0.1:9091"
TOPIC = "scale.bench"
PARTITIONS = 3
MESSAGES = 60000


def ensure_topic() -> None:
    import subprocess

    base = [
        "docker", "exec", "data260-g1-kafka",
        "/opt/kafka/bin/kafka-topics.sh", "--bootstrap-server", "localhost:29092",
    ]
    subprocess.run([*base, "--delete", "--topic", TOPIC, "--if-exists"], check=False, capture_output=True)
    time.sleep(1)
    created = subprocess.run(
        [*base, "--create", "--topic", TOPIC, "--partitions", str(PARTITIONS), "--replication-factor", "1"],
        check=False, capture_output=True, text=True,
    )
    if created.returncode != 0 and "already exists" not in (created.stderr or "").lower():
        raise RuntimeError(created.stderr.strip() or created.stdout.strip() or "could not create scale.bench")


def publish(n: int) -> dict[int, int]:
    producer = KafkaProducer(
        bootstrap_servers=BOOTSTRAP,
        client_id="scale-producer",
        acks=1,
        linger_ms=5,
        batch_size=32768,
    )
    counts: dict[int, int] = {0: 0, 1: 0, 2: 0}
    futures = []
    for i in range(n):
        key = str(i % PARTITIONS).encode()
        futures.append(producer.send(TOPIC, value=f'{{"n":{i}}}'.encode(), key=key, partition=i % PARTITIONS))
    for future in futures:
        meta = future.get(timeout=30)
        counts[meta.partition] = counts.get(meta.partition, 0) + 1
    producer.flush()
    producer.close()
    return counts


def _consume(group: str, expected: int, counter: mp.Value, ready: mp.Event) -> None:
    consumer = KafkaConsumer(
        TOPIC,
        bootstrap_servers=BOOTSTRAP,
        client_id=f"scale-{group}-{mp.current_process().pid}",
        group_id=group,
        enable_auto_commit=True,
        auto_offset_reset="earliest",
        consumer_timeout_ms=1000,
    )
    assigned = False
    deadline = time.perf_counter() + 90
    while counter.value < expected and time.perf_counter() < deadline:
        if not assigned and consumer.assignment():
            assigned = True
            ready.set()
        batches = consumer.poll(timeout_ms=200, max_records=500)
        got = sum(len(records) for records in batches.values())
        if got:
            with counter.get_lock():
                counter.value += got
    ready.set()
    consumer.close()


def drain(group: str, consumers: int, expected: int) -> dict:
    counter = mp.Value("i", 0)
    ready = [mp.Event() for _ in range(consumers)]
    processes = [
        mp.Process(target=_consume, args=(group, expected, counter, ready[i]), daemon=True)
        for i in range(consumers)
    ]
    started = time.perf_counter()
    for process in processes:
        process.start()
    for event in ready:
        event.wait(timeout=30)
    joined = time.perf_counter()
    deadline = started + 90
    while counter.value < expected and time.perf_counter() < deadline:
        time.sleep(0.05)
    finished = time.perf_counter()
    for process in processes:
        process.join(timeout=5)
        if process.is_alive():
            process.terminate()
    elapsed = finished - started
    drain = max(finished - joined, 0.001)
    return {
        "group": group,
        "consumers": consumers,
        "messages": expected,
        "read": counter.value,
        "join_s": round(joined - started, 3),
        "drain_s": round(finished - joined, 3),
        "elapsed_s": round(elapsed, 3),
        "messages_per_s": round(counter.value / drain, 1),
    }


def chart(rows: list[dict], out: Path) -> None:
    width, height = 520, 240
    left, top, plot_w, plot_h = 56, 32, 420, 150
    peak = max(row["messages_per_s"] or 0 for row in rows) or 1
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#161616"/>',
        '<text x="56" y="22" fill="#eee" font-family="system-ui,sans-serif" font-size="14">Kafka drain rate after join</text>',
    ]
    bar_w = 80
    gap = plot_w / max(len(rows), 1)
    for index, row in enumerate(rows):
        value = row["messages_per_s"] or 0
        h = (value / peak) * plot_h
        x = left + index * gap + 40
        y = top + plot_h - h
        parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w}" height="{h:.1f}" fill="#5b8def"/>')
        parts.append(f'<text x="{x + bar_w / 2:.1f}" y="{y - 6:.1f}" fill="#eee" font-size="12" text-anchor="middle">{value}</text>')
        label = f'{row["consumers"]} consumer' + ("s" if row["consumers"] != 1 else "")
        parts.append(f'<text x="{x + bar_w / 2:.1f}" y="{top + plot_h + 22}" fill="#ccc" font-size="12" text-anchor="middle">{label}</text>')
    parts.append("</svg>")
    out.write_text("\n".join(parts))


def main() -> None:
    ensure_topic()
    # A short pause lets the new topic become visible to the producer.
    time.sleep(1)
    distribution = publish(MESSAGES)
    one = drain("scale-one", 1, MESSAGES)
    three = drain("scale-three", 3, MESSAGES)
    report = {"topic": TOPIC, "partitions": PARTITIONS, "published_per_partition": distribution, "runs": [one, three]}
    out = Path(__file__).resolve().parent / "results"
    out.mkdir(exist_ok=True)
    (out / "kafka-scaling.json").write_text(json.dumps(report, indent=2) + "\n")
    chart([one, three], out / "kafka-scaling.svg")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    mp.set_start_method("spawn")
    try:
        main()
    except Exception as exc:
        print(f"kafka scaling failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise
