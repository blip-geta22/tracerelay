# Runbook

- **Demo**: `make demo`. Baseline passes the gate (exit 0),
  candidate with stall_ms=450 misses the known 500-600 ms stall
  and the gate rejects it (exit 1). Synthetic trace, stated in
  the output.
- **Invalid fixture**: `python3 -m tracerelay.contracts <dir>`
  exits 2 and names the failing check (hash mismatch, backwards
  observed_ms, duplicate seq, non-canonical CSV).
- **Busy database**: SQLite WAL with a 5 s busy timeout, one
  writer. A 503 from the service means retry the same batch
  unchanged; exact duplicates are idempotent.
- **Missing serial data**: no Arduino path yet. Synthetic
  collector only; hardware capture is future work, not claimed.
- **Unexpected alert**: replay the sealed export with both
  `--impl reference` and `--impl ring`; reports must agree
  except the impl field. Then run the compare gate against the
  expected manifest to see miss vs false alarm vs delay.
