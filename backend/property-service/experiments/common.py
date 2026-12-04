"""Shared helpers for the property-service experiment scripts.

Every script talks to the RUNNING services (API on :8111, worker for Kafka paths) through the same
HTTP/Kafka interfaces as real clients, writes CSV + PNG to experiments/results/, and prints the
command, dataset size and machine details.
"""
import csv
import json
import math
import os
import platform
import shlex
import statistics
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
RESULTS = HERE / "results"
RESULTS.mkdir(exist_ok=True)
sys.path.insert(0, str(REPO))

from shared.config import InfraSettings  # noqa: E402

API = os.environ.get("PROPERTY_API", "http://localhost:8111")
SETTINGS = InfraSettings()


# ---------- context ----------

def command_line() -> str:
    return "PYTHONPATH=. .venv/bin/python " + " ".join(shlex.quote(a) for a in
                                                       [os.path.relpath(sys.argv[0], REPO), *sys.argv[1:]])


def _sh(cmd: str) -> str:
    try:
        return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def machine() -> dict:
    return {
        "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "cpu": _sh("sysctl -n machdep.cpu.brand_string") or platform.processor(),
        "cpu_cores": os.cpu_count(),
        "memory_gb": round(int(_sh("sysctl -n hw.memsize") or 0) / 2**30, 1),
        "python": platform.python_version(),
        "docker": _sh("docker version --format '{{.Server.Version}}'"),
        "mysql": "8.4 (Docker)", "redis": "7.4 (Docker)", "kafka": "3.9 (Docker, single broker)",
        "api": "uvicorn, 1 process (./scripts/start-service.sh property-service)",
    }


def dataset() -> dict:
    with mysql() as c:
        cur = c.cursor()
        out = {}
        for t in ("properties", "property_amenities", "property_photos", "availability_blocks"):
            cur.execute(f"SELECT COUNT(*) FROM {t}")
            out[t] = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM properties WHERE status='active'")
        out["active_properties"] = cur.fetchone()[0]
    return out


def header(title: str) -> dict:
    ctx = {"experiment": title, "run_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "command": command_line(), "dataset": dataset(), "machine": machine()}
    print(f"=== {title} ===")
    print(f"command : {ctx['command']}")
    print(f"dataset : {json.dumps(ctx['dataset'])}")
    print(f"machine : {json.dumps(ctx['machine'])}")
    return ctx


def save_context(name: str, ctx: dict, extra: dict | None = None) -> Path:
    path = RESULTS / f"{name}_run.json"
    path.write_text(json.dumps({**ctx, **(extra or {})}, indent=1, default=str))
    return path


# ---------- connections ----------

def mysql():
    import pymysql
    s = SETTINGS
    return pymysql.connect(host=s.mysql_host, port=s.mysql_port, user=s.mysql_user, password=s.mysql_password,
                           database=s.mysql_database, autocommit=True)


def redis_client():
    import redis
    s = SETTINGS
    return redis.Redis(host=s.redis_host, port=s.redis_port, password=s.redis_password or None,
                       decode_responses=True, socket_timeout=2, socket_connect_timeout=2)


def token(user_id, role) -> str:
    from shared.auth import create_access_token
    return create_access_token(user_id, role, expires_minutes=120)


def client(user_id=1001, role="guest"):
    import httpx
    return httpx.Client(base_url=API, timeout=30, headers={"Authorization": f"Bearer {token(user_id, role)}"},
                        limits=httpx.Limits(max_connections=200, max_keepalive_connections=200))


# ---------- stats ----------

def pct(values: list[float], p: float) -> float:
    if not values:
        return float("nan")
    s = sorted(values)
    k = (len(s) - 1) * p / 100
    f, c = math.floor(k), math.ceil(k)
    return s[f] if f == c else s[f] + (s[c] - s[f]) * (k - f)


def summarize(ms: list[float]) -> dict:
    return {"n": len(ms), "avg_ms": round(statistics.fmean(ms), 2) if ms else None,
            "p50_ms": round(pct(ms, 50), 2), "p95_ms": round(pct(ms, 95), 2), "p99_ms": round(pct(ms, 99), 2),
            "max_ms": round(max(ms), 2) if ms else None}


def write_csv(name: str, rows: list[dict]) -> Path:
    path = RESULTS / f"{name}.csv"
    if rows:
        keys = list(dict.fromkeys(k for r in rows for k in r))
        with path.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=keys)
            w.writeheader()
            w.writerows(rows)
    return path


def print_table(rows: list[dict], cols: list[str]) -> None:
    widths = {c: max(len(c), *(len(str(r.get(c, ""))) for r in rows)) for c in cols}
    print(" | ".join(c.ljust(widths[c]) for c in cols))
    print("-+-".join("-" * widths[c] for c in cols))
    for r in rows:
        print(" | ".join(str(r.get(c, "")).ljust(widths[c]) for c in cols))


# ---------- load generation ----------

def run_load(make_request, total: int, concurrency: int) -> tuple[list[dict], float]:
    """Run `total` calls of make_request(client, i) with `concurrency` threads, each with its own HTTP client.
    make_request returns a dict with at least {"ok": bool}; latency_ms is added. Returns (rows, wall_seconds)."""
    rows: list[dict] = [None] * total  # type: ignore[list-item]
    counter = iter(range(total))
    lock = threading.Lock()

    def worker():
        with client() as c:
            while True:
                with lock:
                    i = next(counter, None)
                if i is None:
                    return
                t0 = time.perf_counter()
                try:
                    out = make_request(c, i)
                except Exception as exc:  # noqa: BLE001
                    out = {"ok": False, "error": type(exc).__name__}
                out["latency_ms"] = (time.perf_counter() - t0) * 1000
                rows[i] = out

    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        for _ in range(concurrency):
            pool.submit(worker)
    return rows, time.perf_counter() - start


# ---------- resource sampling ----------

class DockerSampler:
    """Samples CPU% and memory of the MySQL and Redis containers while a load runs."""

    CONTAINERS = ("data260-g1-mysql", "data260-g1-redis")

    def __init__(self):
        self.samples: list[dict] = []
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)

    @staticmethod
    def _mem_mb(text: str) -> float:
        num = float("".join(ch for ch in text if ch.isdigit() or ch == "."))
        unit = text.lstrip("0123456789.").strip().lower()
        return num * {"b": 1 / 2**20, "kib": 1 / 1024, "mib": 1, "gib": 1024}.get(unit, 1)

    def _run(self):
        while not self._stop.is_set():
            out = _sh("docker stats --no-stream --format '{{.Name}};{{.CPUPerc}};{{.MemUsage}}' " + " ".join(self.CONTAINERS))
            for line in out.splitlines():
                name, cpu, mem = line.split(";")
                self.samples.append({"container": name, "cpu_pct": float(cpu.rstrip("%")),
                                     "mem_mb": round(self._mem_mb(mem.split("/")[0].strip()), 1)})
            self._stop.wait(0.5)

    def __enter__(self):
        self._t.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._t.join(timeout=15)

    def summary(self) -> dict:
        out = {}
        for c in self.CONTAINERS:
            s = [x for x in self.samples if x["container"] == c]
            key = "mysql" if "mysql" in c else "redis"
            if s:
                out[f"{key}_cpu_avg_pct"] = round(statistics.fmean(x["cpu_pct"] for x in s), 1)
                out[f"{key}_cpu_max_pct"] = round(max(x["cpu_pct"] for x in s), 1)
                out[f"{key}_mem_max_mb"] = max(x["mem_mb"] for x in s)
        return out


def api_rss_mb() -> float | None:
    pid = _sh("lsof -nP -iTCP:8111 -sTCP:LISTEN -t | tail -1")
    rss = _sh(f"ps -o rss= -p {pid}") if pid else ""
    return round(int(rss) / 1024, 1) if rss.strip().isdigit() else None


def plt():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as pyplot
    pyplot.rcParams.update({"figure.dpi": 120, "axes.grid": True, "grid.alpha": 0.3, "axes.spines.top": False,
                            "axes.spines.right": False})
    return pyplot


PALETTE = {"indexed": "#4C72B0", "fulltext": "#DD8452", "cached": "#55A868", "hit": "#55A868", "miss": "#C44E52",
           "bypass": "#8172B3", "with": "#4C72B0", "without": "#C44E52"}


# ---------- optional synthetic scale-up (always removed afterwards) ----------

BENCH_HOST = 9999
_WORDS = ["quiet", "bright", "family", "downtown", "garden", "modern", "cozy", "spacious", "historic", "studio",
          "workspace", "hot", "tub", "pool", "view", "park", "lake", "trail", "loft", "patio", "fireplace", "balcony"]


def add_bench_rows(n: int, seed: int = 7) -> int:
    """Insert n synthetic ACTIVE listings (host_id 9999) in the six seed cities, with amenities.
    Call remove_bench_rows() in a finally block."""
    import random
    if n <= 0:
        return 0
    rng = random.Random(seed)
    cities = ["San Jose", "Sunnyvale", "Cupertino", "Santa Clara", "Mountain View", "Palo Alto"]
    types = ["apartment", "house", "condo", "cabin", "private_room", "shared_room"]
    amen = ["wifi", "kitchen", "parking", "washer", "air_conditioning", "heating", "pool", "pet_friendly",
            "workspace", "tv", "hot_tub", "ev_charger"]
    with mysql() as c:
        cur = c.cursor()
        for start in range(0, n, 2000):
            rows = []
            for _ in range(min(2000, n - start)):
                words = " ".join(rng.choice(_WORDS) for _ in range(30))
                rows.append((BENCH_HOST, f"[bench] {rng.choice(_WORDS).title()} {rng.choice(types)} stay",
                             f"Synthetic benchmark listing. {words}.", rng.choice(types), "1 Bench St",
                             rng.choice(cities), "CA", "95000", 37.3, -122.0, rng.randint(1, 10), rng.randint(0, 5),
                             1.0, rng.randint(60, 600), 20, "active",
                             round(rng.uniform(3.5, 5), 2), rng.randint(1, 200)))
            cur.executemany(
                "INSERT INTO properties (host_id,title,description,property_type,address_line1,city,state,postal_code,"
                "latitude,longitude,capacity,bedrooms,bathrooms,nightly_price,cleaning_fee,status,rating,review_count) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", rows)
        cur.execute("SELECT property_id FROM properties WHERE host_id=%s", (BENCH_HOST,))
        ids = [r[0] for r in cur.fetchall()]
        am_rows = [(pid, a) for pid in ids for a in rng.sample(amen, rng.randint(3, 8))]
        for start in range(0, len(am_rows), 5000):
            cur.executemany("INSERT IGNORE INTO property_amenities (property_id, amenity) VALUES (%s,%s)",
                            am_rows[start:start + 5000])
        cur.execute("ANALYZE TABLE properties, property_amenities")
        cur.fetchall()
    redis_client().incr("search_epoch")
    return len(ids)


def reset_property_auto_increment() -> int:
    """After experiment rows are removed, set properties.AUTO_INCREMENT back to MAX(property_id) + 1
    (241 on the plain seed) so the next real listing does not inherit a gap. Only called after the
    experiment's own rows are gone; the value is computed from the rows that remain, so it can never
    collide with an existing listing."""
    with mysql() as c:
        cur = c.cursor()
        cur.execute("SELECT COALESCE(MAX(property_id), 0) + 1 FROM properties")
        nxt = int(cur.fetchone()[0])
        cur.execute(f"ALTER TABLE properties AUTO_INCREMENT = {nxt}")   # integer from MAX(); DDL cannot bind it
        cur.execute("SET SESSION information_schema_stats_expiry = 0")   # read the live value, not cached stats
        cur.execute("SELECT AUTO_INCREMENT FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'properties'")
        return int(cur.fetchone()[0])


def remove_bench_rows() -> int:
    with mysql() as c:
        cur = c.cursor()
        n = cur.execute("DELETE FROM properties WHERE host_id=%s", (BENCH_HOST,))
        cur.execute("ANALYZE TABLE properties, property_amenities")
        cur.fetchall()
    print(f"properties AUTO_INCREMENT reset to {reset_property_auto_increment()}")
    try:
        redis_client().incr("search_epoch")
    except Exception:  # noqa: BLE001
        pass
    return n


# ---------- rate-limit guard ----------

def require_rate_limit_room(planned_requests_per_user: int) -> None:
    """Stop before measuring if the API's per-user limit (API doc 2.6) would turn requests into 429s.
    Load experiments need the service started with PROPERTY_RATE_LIMIT_PER_MINUTE=0."""
    import httpx
    try:
        limit = httpx.get(f"{API}/", timeout=5).json().get("rate_limit_per_minute")
    except Exception as exc:  # noqa: BLE001
        sys.exit(f"Cannot reach the property-service API at {API} ({type(exc).__name__}). Start it first:\n"
                 "  PROPERTY_RATE_LIMIT_PER_MINUTE=0 ./scripts/start-service.sh property-service")
    if limit is None:
        sys.exit("The running property-service does not report rate_limit_per_minute (old version?). Restart it with:\n"
                 "  PROPERTY_RATE_LIMIT_PER_MINUTE=0 ./scripts/start-service.sh property-service")
    if limit and planned_requests_per_user > limit:
        sys.exit(f"STOP: property-service limits each user to {limit} requests per minute (API doc 2.6), but this "
                 f"experiment sends up to {planned_requests_per_user} requests as one user, so results would contain "
                 "429 RATE_LIMITED responses instead of real latencies.\n"
                 "Restart the API with the limit disabled for load experiments:\n"
                 "  PROPERTY_RATE_LIMIT_PER_MINUTE=0 ./scripts/start-service.sh property-service\n"
                 "and run this command again.")
    print(f"rate limit check: {'disabled (0)' if not limit else f'{limit}/min'}; planned {planned_requests_per_user} "
          "requests per user -> OK")
