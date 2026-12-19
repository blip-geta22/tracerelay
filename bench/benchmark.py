"""TraceRelay benchmark harness (Day 8). Real measurements only.

Three parts, all on seeded synthetic input:
1. End-to-end replay CLI (CSV parse + detect + window + JSON out)
   at 10K/100K/1M events, window 3 and 1024, reference vs ring,
   median of repeated runs, peak child RSS.
2. Window-update micro-benchmark via bench_window (no parse/I/O),
   isolating O(window) rescan vs O(1) ring update.
3. SQLite ingest: committed-batch latency percentiles and
   acknowledged events/sec through tracerelay.store.

    python bench/benchmark.py --output results/benchmarks.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
import resource
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tracerelay.store import Store  # noqa: E402

HEADER = "session_id,device_id,seq,device_elapsed_ms,observed_ms,value"


def gen_trace(n: int, seed: int = 12345) -> str:
    rows = [HEADER]
    state = seed
    for i in range(n):
        state = (state * 1664525 + 1013904223) % 2**32
        value = (state >> 16) % 1024
        t = i * 100
        rows.append(f"bench,dev-1,{i},{t},{t},{value}")
    return "\n".join(rows) + "\n"


def percentile(sorted_values, q):
    if not sorted_values:
        return None
    idx = min(len(sorted_values) - 1, int(q * len(sorted_values)))
    return sorted_values[idx]


def bench_cli(binary: Path, tmp: Path, n: int, window: int,
              repeats: int) -> dict:
    csv_text = gen_trace(n)
    trace = tmp / f"trace-{n}.csv"
    trace.write_text(csv_text, encoding="utf-8")
    rules = tmp / f"rules-{window}.conf"
    rules.write_text(f"stall_ms=300\nflatline_samples=4\n"
                     f"window_samples={window}\n", encoding="utf-8")
    result = {"events": n, "window_samples": window,
              "trace_sha256": hashlib.sha256(csv_text.encode()).hexdigest(),
              "repeats": repeats}
    checksums = {}
    for impl in ("reference", "ring"):
        times = []
        for _ in range(repeats):
            t0 = time.perf_counter()
            out = subprocess.run(
                [str(binary), "--input", str(trace), "--end-ms",
                 str(n * 100), "--config", str(rules), "--impl", impl],
                capture_output=True, text=True, check=True)
            times.append(time.perf_counter() - t0)
            checksums[impl] = json.loads(out.stdout)["window"]["checksum"]
        median = statistics.median(times)
        result[impl] = {
            "median_s": median,
            "min_s": min(times),
            "max_s": max(times),
            "events_per_s": n / median,
        }
    assert checksums["reference"] == checksums["ring"], "parity failure"
    result["window_checksum"] = checksums["ring"]
    result["peak_child_rss_kb"] = \
        resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return result


def bench_ingest(tmp: Path, total_events: int = 51200,
                 batch: int = 256) -> dict:
    db = tmp / "bench.db"
    latencies_ms = []
    with Store(str(db)) as store:
        store.create_session("bench", "dev-1", "synthetic", 100)
        seq = 0
        start = time.perf_counter()
        while seq < total_events:
            events = [{
                "seq": seq + i,
                "device_elapsed_ms": (seq + i) * 100,
                "observed_ms": (seq + i) * 100,
                "value": (seq + i) % 1024,
            } for i in range(batch)]
            t0 = time.perf_counter()
            store.add_events("bench", events)
            latencies_ms.append((time.perf_counter() - t0) * 1000)
            seq += batch
        elapsed = time.perf_counter() - start
    latencies_ms.sort()
    return {
        "total_events": total_events,
        "batch_size": batch,
        "batches": len(latencies_ms),
        "events_per_s": total_events / elapsed,
        "batch_latency_ms": {
            "p50": percentile(latencies_ms, 0.50),
            "p95": percentile(latencies_ms, 0.95),
            "p99": percentile(latencies_ms, 0.99),
        },
        "note": "request-to-commit latency per 256-event batch, "
                "SQLite WAL synchronous NORMAL, single writer, "
                "in-process store API (no HTTP)",
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default="build/tracerelay-replay")
    parser.add_argument("--bench-window", default="build/bench_window")
    parser.add_argument("--output", default="results/benchmarks.json")
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args(argv)

    binary, bench_window = Path(args.binary), Path(args.bench_window)
    with tempfile.TemporaryDirectory() as tmp_name:
        tmp = Path(tmp_name)
        cli = [bench_cli(binary, tmp, n, window, args.repeats)
               for n in (10_000, 100_000, 1_000_000)
               for window in (3, 1024)]
        micro = []
        for n, window in ((1_000_000, 3), (1_000_000, 1024)):
            out = subprocess.run(
                [str(bench_window), str(n), str(window), str(args.repeats)],
                capture_output=True, text=True, check=True)
            micro.append(json.loads(out.stdout))
        ingest = bench_ingest(tmp)

    cpu = ""
    for line in Path("/proc/cpuinfo").read_text().splitlines():
        if line.startswith("model name"):
            cpu = line.split(":", 1)[1].strip()
            break
    result = {
        "schema_version": 1,
        "machine": {
            "cpu": cpu,
            "platform": platform.platform(),
            "python": platform.python_version(),
        },
        "cli_end_to_end": cli,
        "window_micro": micro,
        "ingest": ingest,
    }
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    for row in cli:
        print(f"cli n={row['events']} w={row['window_samples']}: "
              f"ref {row['reference']['events_per_s']:,.0f} ev/s, "
              f"ring {row['ring']['events_per_s']:,.0f} ev/s")
    for row in micro:
        print(f"micro n={row['events']} w={row['window']}: "
              f"ref {row['reference_median_s']:.4f}s, "
              f"ring {row['ring_median_s']:.4f}s")
    print(f"ingest {ingest['events_per_s']:,.0f} ev/s, "
          f"p95 batch {ingest['batch_latency_ms']['p95']:.2f} ms")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
