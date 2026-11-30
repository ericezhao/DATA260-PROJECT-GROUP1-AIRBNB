#!/usr/bin/env bash
# Run the analytics JMeter plans at 1, 5, 10 and 20 threads, then the Kafka
# scaling and retry/dead-letter measurements.
# Usage, from the repository root: ./tests/jmeter/run.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"
JAVA_HOME="${JAVA_HOME:-/opt/homebrew/opt/openjdk@21}"
export JAVA_HOME
export PATH="$JAVA_HOME/bin:$PATH"
JMETER="${JMETER:-$(brew --prefix jmeter)/bin/jmeter}"
OUT="$ROOT/tests/jmeter/results"
mkdir -p "$OUT"
PROPS="$ROOT/tests/jmeter/user.properties"

curl -sf "http://127.0.0.1:8151/health" >/dev/null

TOKEN_SERVICE="$(PYTHONPATH="$ROOT/backend/analytics-service:$ROOT" "$ROOT/.venv/bin/python" -c 'from shared.auth import create_access_token; print(create_access_token("jmeter", "service"))')"
TOKEN_ADMIN="$(PYTHONPATH="$ROOT/backend/analytics-service:$ROOT" "$ROOT/.venv/bin/python" -c 'from shared.auth import create_access_token; print(create_access_token(1, "admin"))')"

run_plan() {
  local name="$1" plan="$2" token="$3" threads="$4"
  echo "=== $name threads=$threads ==="
  "$JMETER" -n -q "$PROPS" -t "$ROOT/tests/jmeter/$plan" \
    -l "$OUT/$name-t$threads.jtl" \
    -Jthreads="$threads" -Jloops=25 -Jramp=1 \
    -Jtoken="$token" -Jhost=127.0.0.1 -Jport=8151
}

for threads in 1 5 10 20; do
  run_plan dashboard dashboard.jmx "$TOKEN_ADMIN" "$threads"
  run_plan ingest ingest.jmx "$TOKEN_SERVICE" "$threads"
done

PY="$ROOT/.venv/bin/python"
"$PY" "$ROOT/tests/jmeter/summarize.py" "$OUT/dashboard.json" \
  1="$OUT/dashboard-t1.jtl" 5="$OUT/dashboard-t5.jtl" 10="$OUT/dashboard-t10.jtl" 20="$OUT/dashboard-t20.jtl"
"$PY" "$ROOT/tests/jmeter/summarize.py" "$OUT/ingest.json" \
  1="$OUT/ingest-t1.jtl" 5="$OUT/ingest-t5.jtl" 10="$OUT/ingest-t10.jtl" 20="$OUT/ingest-t20.jtl"
PYTHONPATH="$ROOT/backend/analytics-service:$ROOT" "$PY" "$ROOT/tests/jmeter/kafka_scaling.py"
PYTHONPATH="$ROOT/backend/analytics-service:$ROOT" "$PY" "$ROOT/tests/jmeter/retry_dlq.py"
echo "Results are in tests/jmeter/results"
