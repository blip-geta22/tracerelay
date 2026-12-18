# Event contract v1

One device per session. A sealed fixture is a directory with
`events.csv`, `manifest.json`, `expected.json`, `rules.conf`.

## events.csv

Header, exactly:
`session_id,device_id,seq,device_elapsed_ms,observed_ms,value`

Canonical form: UTF-8, LF endings, no leading zeros, nonnegative
integers bounded by 2^31-1, `value` normalized to 0-1023,
`observed_ms` nondecreasing, `seq` unique within the session
(gaps and out-of-order seq are valid; duplicate seq is not).
Rows must match the manifest session/device and end by
`capture_end_ms`.

| Field | Meaning |
|---|---|
| session_id, device_id | Opaque IDs, `[A-Za-z0-9_-]{1,64}`, no real serials |
| seq | Device sequence number, unique in session; retries reuse it |
| device_elapsed_ms | Device-relative time, diagnostics only |
| observed_ms | Collector monotonic observation time; replay uses this |
| value | Integer sensor reading, normalized 0-1023 in v1 |

## manifest.json

`schema_version` (1), `session_id`, `device_id`, `source`
(`synthetic` or `arduino`), `sample_period_ms`, `capture_end_ms`,
`events_sha256` of the exact CSV bytes.

## expected.json

Hand-written labels: `schema_version`, `session_id`,
`trace_sha256`, `config` (`stall_ms`, `flatline_samples`,
`window_samples`), `incidents` (type, start_ms, end_ms,
open_at_end). Fault labels live here, never in event features.

## rules.conf

`key=value` lines for `stall_ms`, `flatline_samples`,
`window_samples`. Unknown or missing keys are rejected.

## Exit codes

Validator and replay CLI: 0 = ok, 2 = invalid input or usage.
Comparison gate (Day 3) adds 1 = candidate regression.
