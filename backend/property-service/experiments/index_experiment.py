#!/usr/bin/env python3
"""Search latency with and without the selected indexes (spec 9 "Database indexing").

    PYTHONPATH=. .venv/bin/python backend/property-service/experiments/index_experiment.py \\
        [--scale 20000] [--requests 300] [--concurrency 1]

Phases, all through POST /properties/search with search_strategy "indexed" (no Redis) and a fixed workload:
  1. with the indexes        (idx_city_status_price on properties, idx_amenity_property on property_amenities)
  2. indexes dropped         (ALTER TABLE ... DROP INDEX)
  3. indexes recreated       (same definitions as database/mysql/03_properties.sql)
The indexes are recreated in a finally block no matter what, and SHOW INDEX is printed at the end.
EXPLAIN (rows examined, key used) is recorded for the main query in each phase. --scale N adds N synthetic
active listings for the run (removed afterwards) so the effect is visible beyond the 240-row seed.
idx_property_dates is not dropped: it is the only index backing the availability_blocks foreign key, so
MySQL refuses to drop it.
Writes results/index_experiment*.csv, index_experiment*.png, index_experiment*_run.json.
"""
import argparse

from common import (require_rate_limit_room, PALETTE, add_bench_rows, header, mysql, plt, print_table, remove_bench_rows, run_load,
                    save_context, summarize, write_csv)

INDEXES = {
    ("properties", "idx_city_status_price"): "CREATE INDEX idx_city_status_price ON properties (city, status, nightly_price)",
    ("property_amenities", "idx_amenity_property"):
        "CREATE INDEX idx_amenity_property ON property_amenities (amenity, property_id)",
}
WORKLOAD = [
    {"location": "San Jose", "price_min": "100.00", "price_max": "250.00", "sort": "price_asc"},
    {"location": "Palo Alto", "guests": 4, "sort": "relevance"},
    {"location": "Sunnyvale", "amenities": ["hot_tub", "ev_charger"], "sort": "rating"},
    {"location": "Cupertino", "price_max": "150.00", "property_types": ["private_room", "shared_room"]},
    {"location": "Mountain View", "amenities": ["pool"], "price_min": "200.00", "sort": "price_desc"},
    {"location": "Santa Clara", "min_rating": 4.5, "sort": "relevance"},
]
EXPLAIN_SQL = ("EXPLAIN SELECT property_id FROM properties WHERE city='San Jose' AND status='active' "
               "AND nightly_price BETWEEN 100 AND 250")


def present() -> set:
    with mysql() as c:
        cur = c.cursor()
        out = set()
        for table, _ in INDEXES:
            cur.execute(f"SHOW INDEX FROM {table}")
            out |= {(table, r[2]) for r in cur.fetchall()}
    return out


def drop_all():
    with mysql() as c:
        cur = c.cursor()
        for (table, name) in INDEXES:
            if (table, name) in present():
                cur.execute(f"ALTER TABLE {table} DROP INDEX {name}")


def restore_all() -> list[str]:
    done = []
    with mysql() as c:
        cur = c.cursor()
        for (table, name), ddl in INDEXES.items():
            if (table, name) not in present():
                cur.execute(ddl)
                done.append(name)
        cur.execute("ANALYZE TABLE properties, property_amenities")
        cur.fetchall()
    return done


def explain() -> dict:
    with mysql() as c:
        cur = c.cursor()
        cur.execute(EXPLAIN_SQL)
        cols = [d[0] for d in cur.description]
        row = dict(zip(cols, cur.fetchone()))
        cur.execute("SELECT COUNT(*) FROM property_amenities")
    return {"explain_type": row["type"], "explain_key": row["key"], "explain_rows": row["rows"],
            "explain_extra": row["Extra"]}


def measure(phase: str, total: int, concurrency: int) -> tuple[dict, list]:
    def req(c, i):
        body = {**WORKLOAD[i % len(WORKLOAD)], "search_strategy": "indexed", "page_size": 20}
        res = c.post("/api/v1/properties/search", json=body)
        return {"ok": res.status_code == 200, "server_query_ms": res.json()["data"]["search_meta"]["query_ms"]
                if res.status_code == 200 else None}
    run_load(req, len(WORKLOAD) * 2, 1)                       # warm-up
    rows, wall = run_load(req, total, concurrency)
    lat = [r["latency_ms"] for r in rows]
    server = [r["server_query_ms"] for r in rows if r["server_query_ms"] is not None]
    s = {"phase": phase, **summarize(lat), "server_query_p50_ms": summarize(server)["p50_ms"],
         "throughput_rps": round(total / wall, 1), "error_rate_pct": round(100 * sum(not r["ok"] for r in rows) / total, 2),
         **explain()}
    for r in rows:
        r["phase"] = phase
    return s, rows


def chart(summary, path):
    pyplot = plt()
    fig, ax = pyplot.subplots(figsize=(7.5, 4))
    phases = [s["phase"] for s in summary]
    colors = [PALETTE["with"], PALETTE["without"], PALETTE["with"]]
    x = range(len(phases))
    ax.bar([i - 0.2 for i in x], [s["p50_ms"] for s in summary], 0.4, color=colors, label="p50")
    ax.bar([i + 0.2 for i in x], [s["p95_ms"] for s in summary], 0.4, color=colors, alpha=0.5, label="p95")
    for i, s in enumerate(summary):
        ax.text(i, s["p95_ms"], f"rows examined\n{s['explain_rows']}", ha="center", va="bottom", fontsize=8)
    ax.set_xticks(list(x))
    ax.set_xticklabels(phases)
    ax.set_ylabel("search latency (ms)")
    ax.set_title("POST /properties/search (indexed strategy) with and without indexes")
    ax.legend()
    fig.tight_layout()
    fig.savefig(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scale", type=int, default=0)
    ap.add_argument("--requests", type=int, default=300)
    ap.add_argument("--concurrency", type=int, default=1)
    args = ap.parse_args()
    require_rate_limit_room(3 * (args.requests + 12))
    tag = f"_scale{args.scale}" if args.scale else ""
    summary, raw = [], []
    try:
        if args.scale:
            print(f"added {add_bench_rows(args.scale)} synthetic listings (host 9999) for this run")
        ctx = header("Index on/off search latency (spec 9)")
        s, r = measure("1 with indexes", args.requests, args.concurrency); summary.append(s); raw += r
        drop_all()
        print(f"dropped: {[n for (_, n) in INDEXES]}")
        s, r = measure("2 indexes dropped", args.requests, args.concurrency); summary.append(s); raw += r
        print(f"recreated: {restore_all()}")
        s, r = measure("3 recreated", args.requests, args.concurrency); summary.append(s); raw += r
    finally:
        leftover = restore_all()                      # no-op unless a phase failed
        if leftover:
            print(f"recreated in cleanup: {leftover}")
        if args.scale:
            print(f"removed {remove_bench_rows()} synthetic listings")
    write_csv(f"index_experiment{tag}", summary)
    write_csv(f"index_experiment{tag}_raw", raw)
    print()
    print_table(summary, ["phase", "n", "avg_ms", "p50_ms", "p95_ms", "p99_ms", "server_query_p50_ms",
                          "throughput_rps", "error_rate_pct", "explain_type", "explain_key", "explain_rows"])
    from common import RESULTS
    chart(summary, RESULTS / f"index_experiment{tag}.png")
    with mysql() as c:
        cur = c.cursor()
        cur.execute("SHOW INDEX FROM properties")
        idx_p = sorted({r[2] for r in cur.fetchall()})
        cur.execute("SHOW INDEX FROM property_amenities")
        idx_a = sorted({r[2] for r in cur.fetchall()})
    print(f"\nindexes at the end: properties={idx_p}; property_amenities={idx_a}")
    save_context(f"index_experiment{tag}", ctx, {"scale": args.scale, "summary": summary,
                                                 "indexes_at_end": {"properties": idx_p, "property_amenities": idx_a}})


if __name__ == "__main__":
    main()
