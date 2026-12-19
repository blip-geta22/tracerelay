# Measured results (synthetic input only)

Machine: AMD EPYC 9D25 126-Core Processor, Linux-7.0.0-58-generic-x86_64-with-glibc2.39, Python 3.12.3. Release C++ build, median of 5 runs. Raw data: `benchmarks.json`, `evaluation.json` in this directory. Reproduce: `make bench` and `make eval`.

## End-to-end replay CLI (CSV parse + detect + window + JSON)

| events | window | reference ev/s | ring ev/s |
|---|---|---|---|
| 10,000 | 3 | 809,227 | 833,670 |
| 10,000 | 1024 | 561,672 | 821,509 |
| 100,000 | 3 | 890,115 | 900,987 |
| 100,000 | 1024 | 585,916 | 874,432 |
| 1,000,000 | 3 | 759,786 | 778,595 |
| 1,000,000 | 1024 | 528,602 | 781,014 |

At window 3 parsing dominates and the two paths are within noise. At window 1024 the reference rescan costs real time end to end; ring stays flat. Peak child RSS at 1M events: 218 MB.

## Window-update micro-benchmark (no parse/I/O, 1M events)

| window | reference median | ring median |
|---|---|---|
| 3 | 0.0033 s | 0.0050 s |
| 1024 | 0.5751 s | 0.0042 s |

Ring is about 138x faster at window 1024 and slightly slower at window 3, where modulo indexing costs more than rescanning 3 values. Both paths produce identical checksums at every size (asserted in the harness).

## SQLite ingest

51,200 events in 256-event committed batches: 168,881 events/sec, batch latency p50 1.41 ms, p95 1.56 ms, p99 2.91 ms. request-to-commit latency per 256-event batch, SQLite WAL synchronous NORMAL, single writer, in-process store API (no HTTP).

The first run of this benchmark measured about 4,800 events/sec because duplicate checking loaded the whole session per batch. Restricting the lookup to the batch's sequence numbers fixed it; the numbers above are after the fix.

## Held-out synthetic evaluation

Seed 20261218, 20 validation + 40 test sessions, 60 s each, 4 labeled faults per session (2 stalls, 2 flatlines), match tolerance 100 ms. Threshold selected on validation only: stall_ms=300.

| split | stall_ms | precision | recall | false/hour | mean delay ms |
|---|---|---|---|---|---|
| test chosen | 300 | 1.000 | 1.000 | 0.0 | 0 |
| test degraded | 700 | 0.708 | 0.500 | 49.5 | 0 |

Labels are known by construction and the synthetic signal has no accidental faults, so perfect scores at the chosen threshold check rule correctness, not real-world accuracy. The degraded threshold shows the evaluation can fail: at stall_ms=700 half the stall labels are missed and shifted alerts count as false alarms under the 100 ms tolerance. No hardware or ML results are claimed; not measured.
