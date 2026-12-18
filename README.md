# TraceRelay

Record a sensor session once. Replay it through two versions of the
monitoring logic. Show whether a change missed a known incident,
raised a false alarm, or alerted later, reproducibly on a laptop
without the original hardware.

**Status: Day 1-5 built locally.** Contract validator, golden
fixture, C++ stall + flatline detectors, comparison gate, SQLite
idempotent ingest, and a local HTTP service (FastAPI adapter with a
stdlib fallback, same contract). No benchmarks, adoption, or
hardware results are claimed.

## Quickstart

```sh
python3 -m tracerelay.collector fixtures/golden   # regenerate fixture
python3 -m tracerelay.contracts fixtures/golden   # validate it
python3 -m pytest                                  # Python tests

cmake -S . -B build && cmake --build build
ctest --test-dir build --output-on-failure
./build/tracerelay-replay --input fixtures/golden/events.csv \
  --end-ms 1000 --config fixtures/golden/rules.conf --impl reference \
  --output baseline.json
python3 -m tracerelay.compare --expected fixtures/golden/expected.json \
  --baseline baseline.json --candidate baseline.json   # exit 0: pass
python3 -m tracerelay.service --db tracerelay.db       # 127.0.0.1:8000
```

Golden fixture: samples at 0/100/200/600/700/800 ms, stall threshold
300 ms. Expected result is one closed stall, 500-600 ms: the last
sample before the gap is at 200 ms, so the stall opens at
200 + 300 = 500 ms and the 600 ms sample closes it.

## Architecture so far

```text
seeded generator (tracerelay/collector.py)
 -> HTTP ingest (tracerelay/service.py, loopback, scoped tokens)
 -> SQLite event log (tracerelay/store.py): dedupe, seal, export
 -> sealed fixture: events.csv + manifest.json + expected.json
 -> contract validator (tracerelay/contracts.py, detects nothing)
 -> C++ replay (replay/): virtual clock, stall + flatline detectors
 -> JSON report -> comparison gate (tracerelay/compare.py)
    exit 0 pass, 1 candidate regression, 2 invalid input/baseline
```

Python owns I/O and validation. C++ owns replay and incident
decisions. Expected labels are hand-written constants, never computed
by detector code. See `docs/contract.md` and `docs/decisions.md`.

## Roadmap

Done: Day 3 flatline + comparison CLI, Day 4 SQLite idempotent
ingest, Day 5 HTTP service. Next: Day 6 ring-buffer parity, Day 7
CI regression gate, Day 8 measured benchmarks, Day 9 held-out
evaluation, Day 10 fresh-clone release review. Priority when
tuning: fewer false alarms over earlier alerts, so the compare
gate defaults to zero false-alarm and zero delay-regression budget.

## Limitations

Synthetic data only so far. One device per session. Rolling-window
metrics are parsed in config but not yet implemented (Day 6). No
Arduino capture yet. The HTTP service is a defensive local demo,
not production auth; no-token mode is local-only.
