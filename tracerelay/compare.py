"""Comparison gate for TraceRelay replay reports (Day 3).

Checks a candidate monitoring change against hand-written expected
labels and a baseline report, on the same trace:

    python -m tracerelay.compare --expected fixtures/golden/expected.json \
        --baseline baseline.json --candidate candidate.json \
        --output diff.json

Exit codes: 0 = candidate passes, 1 = candidate regression,
2 = invalid input or invalid baseline. A bad baseline never
produces a passing candidate evaluation.

Matching: one prediction matches at most one label of the same type
within the tolerance on start and end (and the same open_at_end),
assigned greedily by smallest start difference with deterministic
tie-breaking. Unmatched predictions are false alarms; unmatched
labels are misses.

Gate defaults follow Dave's priority, fewer false alarms over
earlier alerts: zero false-alarm budget and zero detection-delay
regression budget. The match tolerance is one nominal sample
period of the golden fixture (100 ms) unless overridden.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

INCIDENT_TYPES = ("stall", "flatline")
MAX_INT = 2**31 - 1


class CompareError(ValueError):
    """Invalid input or baseline; maps to exit code 2."""


def _check_int(name, value):
    if isinstance(value, bool) or not isinstance(value, int):
        raise CompareError(f"{name} must be an integer, got {value!r}")
    if not 0 <= value <= MAX_INT:
        raise CompareError(f"{name}={value} out of range [0, {MAX_INT}]")
    return value


def _validate_incidents(raw, where):
    if not isinstance(raw, list):
        raise CompareError(f"{where}: incidents must be a list")
    incidents = []
    for i, inc in enumerate(raw):
        if not isinstance(inc, dict) or inc.get("type") not in INCIDENT_TYPES:
            raise CompareError(f"{where}: incidents[{i}].type must be stall or flatline")
        start = _check_int(f"{where} incidents[{i}].start_ms", inc.get("start_ms"))
        end = _check_int(f"{where} incidents[{i}].end_ms", inc.get("end_ms"))
        if end < start:
            raise CompareError(f"{where}: incidents[{i}] end_ms < start_ms")
        if not isinstance(inc.get("open_at_end"), bool):
            raise CompareError(f"{where}: incidents[{i}].open_at_end must be a boolean")
        incidents.append(
            {"type": inc["type"], "start_ms": start, "end_ms": end,
             "open_at_end": inc["open_at_end"]}
        )
    return incidents


def load_expected(path) -> dict:
    data = _load_json(path, "expected")
    if data.get("schema_version") != 1:
        raise CompareError("expected: unsupported schema_version")
    config = data.get("config")
    if not isinstance(config, dict):
        raise CompareError("expected: config must be an object")
    for key in ("stall_ms", "flatline_samples", "window_samples"):
        _check_int(f"expected config.{key}", config.get(key))
    return {
        "session_id": data.get("session_id"),
        "trace_sha256": data.get("trace_sha256"),
        "config": {k: config[k] for k in ("stall_ms", "flatline_samples", "window_samples")},
        "incidents": _validate_incidents(data.get("incidents"), "expected"),
    }


def load_report(path, where) -> dict:
    data = _load_json(path, where)
    if data.get("schema_version") != 1:
        raise CompareError(f"{where}: unsupported schema_version")
    if data.get("status") not in ("ok", "no_data"):
        raise CompareError(f"{where}: status must be ok or no_data")
    config = data.get("config")
    if not isinstance(config, dict):
        raise CompareError(f"{where}: config must be an object")
    for key in ("stall_ms", "flatline_samples", "window_samples"):
        _check_int(f"{where} config.{key}", config.get(key))
    return {
        "status": data["status"],
        "event_count": _check_int(f"{where} event_count", data.get("event_count")),
        "capture_end_ms": _check_int(f"{where} capture_end_ms", data.get("capture_end_ms")),
        "trace_sha256": data.get("trace_sha256"),
        "config": {k: config[k] for k in ("stall_ms", "flatline_samples", "window_samples")},
        "incidents": _validate_incidents(data.get("incidents"), where),
    }


def _load_json(path, where):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise CompareError(f"{where}: missing file: {path}")
    except json.JSONDecodeError as exc:
        raise CompareError(f"{where}: invalid JSON: {exc}")
    if not isinstance(data, dict):
        raise CompareError(f"{where}: top level must be an object")
    return data


def match(labels, predictions, tolerance_ms):
    """One-to-one greedy matching, deterministic tie-breaking.

    Returns (matches, misses, false_alarms) where matches is a list
    of (label, prediction) pairs."""
    pairs = []
    for li, label in enumerate(labels):
        for pi, pred in enumerate(predictions):
            if pred["type"] != label["type"]:
                continue
            if pred["open_at_end"] != label["open_at_end"]:
                continue
            d_start = abs(pred["start_ms"] - label["start_ms"])
            d_end = abs(pred["end_ms"] - label["end_ms"])
            if d_start <= tolerance_ms and d_end <= tolerance_ms:
                pairs.append((d_start, d_end, li, pi))
    pairs.sort()
    used_labels, used_preds, matches = set(), set(), []
    for _, _, li, pi in pairs:
        if li in used_labels or pi in used_preds:
            continue
        used_labels.add(li)
        used_preds.add(pi)
        matches.append((labels[li], predictions[pi]))
    misses = [label for i, label in enumerate(labels) if i not in used_labels]
    false_alarms = [p for i, p in enumerate(predictions) if i not in used_preds]
    return matches, misses, false_alarms


def _metrics(matches, misses, false_alarms):
    tp, fn, fp = len(matches), len(misses), len(false_alarms)
    return {
        "matched": tp,
        "misses": fn,
        "false_alarms": fp,
        "precision": tp / (tp + fp) if tp + fp else 1.0,
        "recall": tp / (tp + fn) if tp + fn else 1.0,
    }


def compare(expected, baseline, candidate, tolerance_ms=100,
            false_alarm_budget=0, delay_regression_budget_ms=0):
    """Run the gate. Returns (exit_code, diff_dict)."""
    # Same trace, same evaluation settings. Different rule config in
    # the candidate is expected; that is the change under test.
    for where, report in (("baseline", baseline), ("candidate", candidate)):
        sha = report.get("trace_sha256")
        if sha is not None and expected.get("trace_sha256") is not None \
                and sha != expected["trace_sha256"]:
            raise CompareError(f"{where}: trace_sha256 does not match expected trace")
    if baseline["capture_end_ms"] != candidate["capture_end_ms"]:
        raise CompareError("baseline and candidate capture_end_ms differ")
    if baseline["event_count"] != candidate["event_count"]:
        raise CompareError("baseline and candidate event_count differ")
    if baseline["config"] != expected["config"]:
        raise CompareError(
            "baseline config does not match expected config; "
            "the baseline must be the reference rules"
        )

    labels = expected["incidents"]
    b_matches, b_misses, b_false = match(labels, baseline["incidents"], tolerance_ms)
    diff = {
        "schema_version": 1,
        "tolerance_ms": tolerance_ms,
        "false_alarm_budget": false_alarm_budget,
        "delay_regression_budget_ms": delay_regression_budget_ms,
        "baseline": _metrics(b_matches, b_misses, b_false),
    }
    if b_misses or b_false:
        diff["status"] = "invalid_baseline"
        diff["baseline_misses"] = b_misses
        diff["baseline_false_alarms"] = b_false
        return 2, diff

    c_matches, c_misses, c_false = match(labels, candidate["incidents"], tolerance_ms)
    baseline_delay = {
        id(label): pred["start_ms"] - label["start_ms"] for label, pred in b_matches
    }
    delay_regressions = []
    for label, pred in c_matches:
        delay = pred["start_ms"] - label["start_ms"]
        regression = delay - baseline_delay[id(label)]
        if regression > delay_regression_budget_ms:
            delay_regressions.append({
                "type": label["type"],
                "label_start_ms": label["start_ms"],
                "candidate_start_ms": pred["start_ms"],
                "delay_ms": delay,
                "regression_ms": regression,
            })

    diff["candidate"] = _metrics(c_matches, c_misses, c_false)
    diff["misses"] = c_misses
    diff["false_alarms"] = c_false
    diff["delay_regressions"] = delay_regressions
    regressed = bool(c_misses) or len(c_false) > false_alarm_budget \
        or bool(delay_regressions)
    diff["status"] = "regression" if regressed else "pass"
    return (1 if regressed else 0), diff


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="tracerelay.compare")
    parser.add_argument("--expected", required=True)
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--output")
    parser.add_argument("--tolerance-ms", type=int, default=100)
    parser.add_argument("--false-alarm-budget", type=int, default=0)
    parser.add_argument("--delay-regression-budget-ms", type=int, default=0)
    args = parser.parse_args(argv)
    for name in ("tolerance_ms", "false_alarm_budget", "delay_regression_budget_ms"):
        if getattr(args, name) < 0:
            print(f"error: --{name.replace('_', '-')} must be >= 0", file=sys.stderr)
            return 2
    try:
        expected = load_expected(args.expected)
        baseline = load_report(args.baseline, "baseline")
        candidate = load_report(args.candidate, "candidate")
        code, diff = compare(
            expected, baseline, candidate,
            tolerance_ms=args.tolerance_ms,
            false_alarm_budget=args.false_alarm_budget,
            delay_regression_budget_ms=args.delay_regression_budget_ms,
        )
    except CompareError as exc:
        print(f"INVALID: {exc}", file=sys.stderr)
        return 2
    text = json.dumps(diff, indent=2) + "\n"
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    print(text, end="")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
