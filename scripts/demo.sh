#!/usr/bin/env bash
# TraceRelay demo (Day 7): synthetic golden trace, baseline passes,
# candidate with stall_ms=450 misses the known stall and the
# regression gate fails it with exit 1. That failure is the point.
set -u
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"

echo "== validate golden fixture (synthetic) =="
$PY -m tracerelay.contracts fixtures/golden || exit 2

cmake -S . -B build -DCMAKE_BUILD_TYPE=Release >/dev/null || exit 2
cmake --build build >/dev/null || exit 2

echo "== baseline replay (stall_ms=300, ring) =="
./build/tracerelay-replay --input fixtures/golden/events.csv \
  --end-ms 1000 --config fixtures/golden/rules.conf --impl ring \
  --output /tmp/tracerelay-baseline.json || exit 2
cat /tmp/tracerelay-baseline.json

echo "== candidate replay (stall_ms=450: threshold raised) =="
printf 'stall_ms=450\nflatline_samples=4\nwindow_samples=3\n' \
  > /tmp/tracerelay-candidate.conf
./build/tracerelay-replay --input fixtures/golden/events.csv \
  --end-ms 1000 --config /tmp/tracerelay-candidate.conf --impl ring \
  --output /tmp/tracerelay-candidate.json || exit 2
cat /tmp/tracerelay-candidate.json

echo "== regression gate: baseline vs itself (expect pass, exit 0) =="
$PY -m tracerelay.compare --expected fixtures/golden/expected.json \
  --baseline /tmp/tracerelay-baseline.json \
  --candidate /tmp/tracerelay-baseline.json
echo "gate exit: $?"

echo "== regression gate: candidate (expect regression, exit 1) =="
$PY -m tracerelay.compare --expected fixtures/golden/expected.json \
  --baseline /tmp/tracerelay-baseline.json \
  --candidate /tmp/tracerelay-candidate.json
code=$?
echo "gate exit: $code"
if [ "$code" -ne 1 ]; then
  echo "DEMO FAILED: candidate should have been rejected with exit 1"
  exit 1
fi
echo "DEMO OK: gate caught the missed 500-600 ms stall."
