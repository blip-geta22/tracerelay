"""Held-out synthetic evaluation for TraceRelay rules (Day 9).

Generates whole synthetic sessions with injected, labeled faults
(stall dropouts and flatline runs), then replays each session
through the C++ detector binary. Labels come from the injection
parameters, never from detector output. Sessions are split by
whole session: stall threshold is selected on validation sessions,
then reported once on untouched test sessions. Synthetic results
say nothing about real hardware; they check that the rules detect
the faults they claim to detect and how a worse threshold degrades.

    python -m tracerelay.evaluate --binary build/tracerelay-replay \
        --output results/evaluation.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import statistics
import subprocess
import tempfile
from pathlib import Path

from tracerelay.compare import match

PERIOD_MS = 100
SLOTS = 600  # 60 s session at 100 ms period
HEADER = "session_id,device_id,seq,device_elapsed_ms,observed_ms,value"


def generate_session(rng: random.Random, session_id: str):
    """One synthetic session. Returns (csv_text, capture_end_ms, labels).

    Values random-walk and never repeat consecutively outside an
    injected flatline, and gaps occur only where a stall is
    injected, so every label is known by construction.
    """
    values = []
    value = rng.randint(300, 700)
    for _ in range(SLOTS):
        values.append(value)
        step = rng.choice([-1, 1]) * rng.randint(1, 20)
        value = max(0, min(1023, value + step))
        if value == values[-1]:
            value = (value + 1) % 1024

    dropped = set()
    labels = []
    # Two stall dropouts and two flatlines at separated positions.
    starts = rng.sample(range(60, SLOTS - 80, 120), 4)
    kinds = ["stall", "stall", "flatline", "flatline"]
    rng.shuffle(kinds)
    for start, kind in zip(sorted(starts), kinds):
        if kind == "stall":
            drop = rng.randint(4, 8)  # gap of 500-900 ms
            for slot in range(start, start + drop):
                dropped.add(slot)
            labels.append({
                "type": "stall",
                "start_ms": (start - 1) * PERIOD_MS + 300,
                "end_ms": (start + drop) * PERIOD_MS,
                "open_at_end": False,
            })
        else:
            length = 8
            const = values[start]
            for slot in range(start, start + length):
                values[slot] = const
            if values[start + length] == const:
                values[start + length] = (const + 1) % 1024
            if values[start - 1] == const:
                values[start - 1] = (const + 1) % 1024
            labels.append({
                "type": "flatline",
                # Opens on the 4th identical sample (flatline_samples=4).
                "start_ms": (start + 3) * PERIOD_MS,
                "end_ms": (start + length) * PERIOD_MS,
                "open_at_end": False,
            })

    rows = [HEADER]
    seq = 0
    for slot in range(SLOTS):
        if slot in dropped:
            seq += 1  # lost sample: seq advances, no row arrives
            continue
        t = slot * PERIOD_MS
        rows.append(f"{session_id},dev-1,{seq},{t},{t},{values[slot]}")
        seq += 1
    labels.sort(key=lambda inc: inc["start_ms"])
    return "\n".join(rows) + "\n", SLOTS * PERIOD_MS, labels


def replay(binary: Path, csv_text: str, capture_end_ms: int,
           stall_ms: int, flatline_samples: int = 4) -> list:
    with tempfile.TemporaryDirectory() as tmp:
        trace = Path(tmp) / "events.csv"
        rules = Path(tmp) / "rules.conf"
        trace.write_text(csv_text, encoding="utf-8")
        rules.write_text(
            f"stall_ms={stall_ms}\nflatline_samples={flatline_samples}\n"
            "window_samples=3\n", encoding="utf-8")
        out = subprocess.run(
            [str(binary), "--input", str(trace), "--end-ms",
             str(capture_end_ms), "--config", str(rules),
             "--impl", "ring"],
            capture_output=True, text=True, check=True)
    return json.loads(out.stdout)["incidents"]


def score_sessions(binary: Path, sessions, stall_ms: int) -> dict:
    tp = fp = fn = 0
    delays = []
    total_hours = 0.0
    for csv_text, capture_end_ms, labels in sessions:
        preds = replay(binary, csv_text, capture_end_ms, stall_ms)
        matches, misses, false_alarms = match(labels, preds, 100)
        tp += len(matches)
        fn += len(misses)
        fp += len(false_alarms)
        delays += [pred["start_ms"] - label["start_ms"]
                   for label, pred in matches]
        total_hours += capture_end_ms / 3_600_000
    return {
        "stall_ms": stall_ms,
        "sessions": len(sessions),
        "labels": tp + fn,
        "true_positives": tp,
        "false_alarms": fp,
        "misses": fn,
        "precision": tp / (tp + fp) if tp + fp else 1.0,
        "recall": tp / (tp + fn) if tp + fn else 1.0,
        "false_alerts_per_hour": fp / total_hours if total_hours else 0.0,
        "mean_detection_delay_ms": statistics.mean(delays) if delays else None,
        "max_detection_delay_ms": max(delays) if delays else None,
    }


def evaluate(binary: Path, seed: int = 20261218,
             validation_sessions: int = 20, test_sessions: int = 40) -> dict:
    rng = random.Random(seed)
    validation = [generate_session(rng, f"val-{i}")
                  for i in range(validation_sessions)]
    test = [generate_session(rng, f"test-{i}")
            for i in range(test_sessions)]

    # Threshold selection on validation only: fewest false alarms,
    # then fewest misses, then detection delay closest to the
    # labeled onset (Dave's priority: fewer false alarms over
    # earlier alerts, so no bonus for alerting early).
    candidates = [score_sessions(binary, validation, stall_ms)
                  for stall_ms in (250, 300, 350, 450, 700)]
    chosen = min(candidates,
                 key=lambda r: (r["false_alarms"], r["misses"],
                                abs(r["mean_detection_delay_ms"] or 0)))

    return {
        "schema_version": 1,
        "source": "synthetic",
        "seed": seed,
        "session_seconds": SLOTS * PERIOD_MS / 1000,
        "faults_per_session": 4,
        "match_tolerance_ms": 100,
        "validation": candidates,
        "chosen_stall_ms": chosen["stall_ms"],
        "test_chosen": score_sessions(binary, test, chosen["stall_ms"]),
        "test_degraded_stall_700": score_sessions(binary, test, 700),
        "test_trace_sha256": [
            hashlib.sha256(csv.encode()).hexdigest()
            for csv, _, _ in test[:3]
        ],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default="build/tracerelay-replay")
    parser.add_argument("--output", default="results/evaluation.json")
    parser.add_argument("--seed", type=int, default=20261218)
    args = parser.parse_args(argv)
    result = evaluate(Path(args.binary), seed=args.seed)
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    test = result["test_chosen"]
    print(f"chosen stall_ms={result['chosen_stall_ms']} on validation; "
          f"test precision={test['precision']:.3f} "
          f"recall={test['recall']:.3f} "
          f"false/hour={test['false_alerts_per_hour']:.2f} "
          f"mean delay={test['mean_detection_delay_ms']} ms")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
