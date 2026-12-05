#!/usr/bin/env bash
# Run the analytics JMeter plans at 1, 5, 10, 20, and 100 threads, then the Kafka
# scaling and retry/dead-letter measurements.
# The 100-thread run uses 100 loops (10,000 requests).
# Dashboard ramps in 10 seconds. Ingest ramps in 30 seconds so the client
# does not run out of local ports.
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

# The 100-thread dashboard can run longer than the default JWT lifetime.
TOKEN_SERVICE="$(PYTHONPATH="$ROOT/backend/analytics-service:$ROOT" "$ROOT/.venv/bin/python" -c 'from shared.auth import create_access_token; print(create_access_token("jmeter", "service", expires_minutes=180))')"
TOKEN_ADMIN="$(PYTHONPATH="$ROOT/backend/analytics-service:$ROOT" "$ROOT/.venv/bin/python" -c 'from shared.auth import create_access_token; print(create_access_token(1, "admin", expires_minutes=180))')"

run_plan() {
  local name="$1" plan="$2" token="$3" threads="$4" loops="${5:-25}" ramp="${6:-1}"
  local out="$OUT/$name-t$threads.jtl"
  echo "=== $name threads=$threads loops=$loops ==="
  rm -f "$out"
  "$JMETER" -n -q "$PROPS" -t "$ROOT/tests/jmeter/$plan" \
    -l "$out" \
    -Jthreads="$threads" -Jloops="$loops" -Jramp="$ramp" \
    -Jtoken="$token" -Jhost=127.0.0.1 -Jport=8151
}

for threads in 1 5 10 20; do
  run_plan dashboard dashboard.jmx "$TOKEN_ADMIN" "$threads"
  run_plan ingest ingest.jmx "$TOKEN_SERVICE" "$threads"
done
run_plan dashboard dashboard.jmx "$TOKEN_ADMIN" 100 100 10
run_plan ingest ingest.jmx "$TOKEN_SERVICE" 100 100 30

PY="$ROOT/.venv/bin/python"
"$PY" "$ROOT/tests/jmeter/summarize.py" "$OUT/dashboard.json" \
  1="$OUT/dashboard-t1.jtl" 5="$OUT/dashboard-t5.jtl" 10="$OUT/dashboard-t10.jtl" 20="$OUT/dashboard-t20.jtl"
"$PY" "$ROOT/tests/jmeter/summarize.py" "$OUT/ingest.json" \
  1="$OUT/ingest-t1.jtl" 5="$OUT/ingest-t5.jtl" 10="$OUT/ingest-t10.jtl" 20="$OUT/ingest-t20.jtl"
"$PY" "$ROOT/tests/jmeter/summarize.py" "$OUT/t100.json" \
  ingest="$OUT/ingest-t100.jtl" dashboard="$OUT/dashboard-t100.jtl"
PYTHONPATH="$ROOT/backend/analytics-service:$ROOT" "$PY" "$ROOT/tests/jmeter/kafka_scaling.py"
PYTHONPATH="$ROOT/backend/analytics-service:$ROOT" "$PY" "$ROOT/tests/jmeter/retry_dlq.py"
echo "Results are in tests/jmeter/results"
