# TraceRelay

Record a sensor session once. Replay it through two versions of the
monitoring logic. Show whether a change missed a known incident,
raised a false alarm, or alerted later, reproducibly on a laptop
without the original hardware.

**Status: Days 1-10 built locally.** Contract validator, golden
fixture, C++ stall and flatline detectors, rolling-window metrics
with reference/ring parity, comparison regression gate, SQLite
idempotent ingest, local HTTP service, CI workflow, demo,
measured benchmarks, and held-out synthetic evaluation. All data
is synthetic; no hardware, adoption, or ML results are claimed.

## Quickstart

```sh
python3 -m pip install -e ".[api,dev]"   # pytest, FastAPI adapter
make test        # 43 Python tests + CTest (3 tests)
make demo        # baseline passes gate, bad candidate rejected
make bench       # measured benchmarks -> results/benchmarks.json
make eval        # held-out evaluation -> results/evaluation.json
```

Golden fixture: samples at 0/100/200/600/700/800 ms, stall
threshold 300 ms. Expected result is one closed stall, 500-600 ms:
the last sample before the gap is at 200 ms, so the stall opens at
200 + 300 = 500 ms and the 600 ms sample closes it. The demo
raises the threshold to 450 ms, the candidate misses the stall,
and the regression gate fails it with exit 1. That failure is the
point of the project.

Manual replay:

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release && cmake --build build
./build/tracerelay-replay --input fixtures/golden/events.csv \
  --end-ms 1000 --config fixtures/golden/rules.conf --impl ring \
  --output baseline.json
python3 -m tracerelay.compare --expected fixtures/golden/expected.json \
  --baseline baseline.json --candidate baseline.json   # exit 0: pass
python3 -m tracerelay.service --db tracerelay.db       # 127.0.0.1:8000
```

## Architecture

```text
seeded generator (tracerelay/collector.py)
 -> HTTP ingest (tracerelay/service.py, loopback, scoped tokens)
 -> SQLite event log (tracerelay/store.py): dedupe, seal, export
 -> sealed fixture: events.csv + manifest.json + expected.json
 -> contract validator (tracerelay/contracts.py, detects nothing)
 -> C++ replay (replay/): virtual clock, stall + flatline
    detectors, rolling window (reference rescan or ring buffer)
 -> JSON report -> comparison gate (tracerelay/compare.py)
    exit 0 pass, 1 candidate regression, 2 invalid input/baseline
 -> CI (.github/workflows/ci.yml): pytest, CTest, sanitizers,
    good candidate passes and intentional bad candidate fails
```

Python owns I/O and validation. C++ owns replay and incident
decisions. Expected labels are hand-written constants, never
computed by detector code, so a buggy detector cannot quietly
agree with a buggy label. See `docs/contract.md`,
`docs/decisions.md`, and `docs/runbook.md`.

Tuning priority, chosen by Dave: fewer false alarms over earlier
alerts. The compare gate defaults to zero false-alarm budget and
zero detection-delay regression budget, and evaluation gives no
credit for alerting before the labeled onset.

## Measured results

Full tables, machine, and reproduction commands in
`results/README.md`; raw JSON alongside it. Headlines from the
recorded run (AMD EPYC 9D25, Linux, Release build, median of 5):

- Window update at 1M events, window 1024: ring 0.0042 s vs
  reference rescan 0.5751 s, about 138x, identical checksums.
  At window 3 ring is slightly slower; end to end, CSV parsing
  dominates both paths at small windows (about 780K events/sec
  at 1M events either way).
- SQLite ingest: 51,200 events in 256-event committed batches at
  about 169,000 events/sec, p95 batch latency 1.56 ms. The first
  benchmark run measured about 4,800 events/sec and exposed a
  per-batch full-session scan; the fix and both numbers are
  recorded in `results/README.md`.
- Held-out synthetic evaluation: threshold chosen on 20
  validation sessions, reported on 40 test sessions with 160
  labeled faults. Precision 1.000, recall 1.000, 0 false
  alerts/hour at stall_ms=300. Labels are known by construction
  on clean synthetic data, so this checks rule correctness, not
  hardware accuracy. A degraded stall_ms=700 drops recall to
  0.500, showing the evaluation can fail.

## Limitations

Synthetic data only; no Arduino capture yet, so device clock
equals collector clock in fixtures. One device per session. The
replay parser holds the trace in memory (about 218 MB peak RSS
at 1M events in the recorded run); streaming parse is future
work. The HTTP service is a defensive local demo, not production
auth; no-token mode is local-only. No ML model: the rules
evaluation came first, and a classifier on synthetic labels
would not support a hardware claim.

## License

MIT, see `LICENSE`.
