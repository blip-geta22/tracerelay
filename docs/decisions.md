# Decision log

1. **Labels are sidecar constants.** `expected.json` is hand-written;
   no Python code detects incidents. C++ replay is the only detector,
   so a buggy detector cannot quietly agree with a buggy label.
2. **Dropout = lost samples.** Golden fixture seq jumps 2 -> 6
   (seq 3-5 missing within bounds), modeling lost samples rather
   than a paused device with contiguous seq.
3. **Synthetic clock equality.** On the synthetic source,
   `device_elapsed_ms` equals `observed_ms`. Real Arduino capture
   will separate device clock from collector observation.
4. **Canonical CSV.** UTF-8, LF only, exact header, no leading
   zeros, bounded integers, value normalized to 0-1023. Hashes in
   manifest and expected must match the exact CSV bytes.
5. **Stall opens at the deadline.** Last sample 200 ms + stall_ms
   300 = opens 500 ms, closed by the 600 ms sample. Exact-deadline
   arrival is on time. Silence to capture end is an open tail stall.
   No stall is inferred before the first sample; empty trace is
   `no_data`, not an incident.
6. **Priority: fewer false alarms over earlier alerts** (Dave,
   Dec 18 2026). Match tolerance stays tight and the detection-delay
   budget strict when comparison lands on Day 3; precision first.
7. **Ownership boundary.** Python: I/O, validation, orchestration.
   C++: replay and incident decisions. No second detector in Python.
8. **No invented measurements.** Benchmarks, test counts, and
   accuracy claims only after they are run and recorded.

9. **Flatline opens on the Nth sample.** Start is the arrival of
   the flatline_samples-th identical value, not the first of the
   run, because that is when the monitor can first know. A stall
   ends an open flatline at the stall onset and resets the run.
10. **Compare gate is strict by default.** One-to-one matching
    within 100 ms (one sample period), zero false-alarm budget,
    zero detection-delay regression budget, per decision 6. A bad
    baseline exits 2 and never passes a candidate. Exit codes:
    0 pass, 1 candidate regression, 2 invalid input/baseline.
11. **Idempotent ingest over exactly-once claims.** Exact retries
    are duplicates, conflicting seq rejects the whole batch in one
    transaction, no writes after sealing. SQLite WAL, synchronous
    NORMAL, one local writer. The HTTP core is transport-agnostic:
    FastAPI adapter when installed, stdlib fallback with the same
    contract, loopback bind, per-device ingest tokens and a
    separate operator token. No-token mode is local-only demo.
