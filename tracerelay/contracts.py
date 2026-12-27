"""Event contract validation for TraceRelay fixtures.

Day 1 scope: validate a sealed fixture directory containing
events.csv, manifest.json and expected.json. This module never
detects incidents; expected labels are hand-written constants in
expected.json, so a buggy detector cannot agree with a buggy label.
Exit codes: 0 = valid, 2 = invalid input.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sys
from pathlib import Path

HEADER = ["session_id", "device_id", "seq", "device_elapsed_ms", "observed_ms", "value"]
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
INT_RE = re.compile(r"^(0|[1-9][0-9]*)$")  # canonical: no sign, no leading zeros
MAX_INT = 2**31 - 1
# Cap on how many missing seqs we enumerate. seq can jump to MAX_INT, so
# expanding range(min, max) would allocate billions of entries for a
# two-row fixture. The exact count is always reported; only the list
# is capped.
MAX_MISSING_LISTED = 10_000


def missing_seqs(seqs) -> tuple[list, int]:
    """Return (missing seqs within bounds, capped, exact missing count).

    Walks gaps between sorted present seqs instead of expanding the
    whole [min, max] range, so cost is O(rows + cap), never O(span).
    """
    if not seqs:
        return [], 0
    ordered = sorted(set(seqs))
    listed: list = []
    count = 0
    for prev, cur in zip(ordered, ordered[1:]):
        gap = cur - prev - 1
        if gap <= 0:
            continue
        count += gap
        room = MAX_MISSING_LISTED - len(listed)
        if room > 0:
            listed.extend(range(prev + 1, prev + 1 + min(gap, room)))
    return listed, count


class ContractError(ValueError):
    pass


def _check_int(name, value, lo, hi):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ContractError(f"{name} must be an integer, got {value!r}")
    if not lo <= value <= hi:
        raise ContractError(f"{name}={value} out of range [{lo}, {hi}]")
    return value


def _check_id(name, value):
    if not isinstance(value, str) or not ID_RE.match(value):
        raise ContractError(f"{name} must match [A-Za-z0-9_-]{{1,64}}, got {value!r}")
    return value


def _parse_csv_int(field, text, lineno):
    if not INT_RE.match(text):
        raise ContractError(f"line {lineno}: {field}={text!r} is not a canonical nonnegative integer")
    value = int(text)
    if value > MAX_INT:
        raise ContractError(f"line {lineno}: {field}={value} exceeds {MAX_INT}")
    return value


def load_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ContractError(f"missing file: {path.name}")
    except json.JSONDecodeError as exc:
        raise ContractError(f"{path.name}: invalid JSON: {exc}")
    if not isinstance(data, dict):
        raise ContractError(f"{path.name}: top level must be an object")
    return data


def validate_fixture(fixture_dir: Path) -> dict:
    """Validate one fixture directory. Returns a summary dict."""
    fixture_dir = Path(fixture_dir)
    manifest = load_json(fixture_dir / "manifest.json")
    expected = load_json(fixture_dir / "expected.json")

    # type() is int, not ==: JSON true would otherwise pass as 1.
    if type(manifest.get("schema_version")) is not int or manifest["schema_version"] != 1:
        raise ContractError(f"unsupported schema_version: {manifest.get('schema_version')!r}")
    session_id = _check_id("session_id", manifest.get("session_id"))
    device_id = _check_id("device_id", manifest.get("device_id"))
    source = manifest.get("source")
    if source not in ("synthetic", "arduino"):
        raise ContractError(f"source must be synthetic or arduino, got {source!r}")
    period = _check_int("sample_period_ms", manifest.get("sample_period_ms"), 1, MAX_INT)
    capture_end = _check_int("capture_end_ms", manifest.get("capture_end_ms"), 0, MAX_INT)
    manifest_sha = manifest.get("events_sha256")
    if not isinstance(manifest_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", manifest_sha):
        raise ContractError("manifest events_sha256 must be a lowercase sha256 hex digest")

    csv_path = fixture_dir / "events.csv"
    try:
        raw = csv_path.read_bytes()
    except FileNotFoundError:
        raise ContractError("missing file: events.csv")
    if b"\r" in raw:
        raise ContractError("events.csv must use LF line endings only")
    sha = hashlib.sha256(raw).hexdigest()
    if sha != manifest_sha:
        raise ContractError("events.csv sha256 does not match manifest")

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ContractError(f"events.csv is not UTF-8: {exc}")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows or rows[0] != HEADER:
        raise ContractError(f"events.csv header must be exactly: {','.join(HEADER)}")

    seen_seq = set()
    prev_observed = None
    seqs = []
    for lineno, row in enumerate(rows[1:], start=2):
        if len(row) != len(HEADER):
            raise ContractError(f"line {lineno}: expected {len(HEADER)} fields, got {len(row)}")
        r_session, r_device, r_seq, r_elapsed, r_observed, r_value = row
        if r_session != session_id:
            raise ContractError(f"line {lineno}: session_id {r_session!r} != manifest {session_id!r}")
        if r_device != device_id:
            raise ContractError(f"line {lineno}: device_id {r_device!r} != manifest {device_id!r}")
        seq = _parse_csv_int("seq", r_seq, lineno)
        _parse_csv_int("device_elapsed_ms", r_elapsed, lineno)
        observed = _parse_csv_int("observed_ms", r_observed, lineno)
        value = _parse_csv_int("value", r_value, lineno)
        if value > 1023:
            raise ContractError(f"line {lineno}: value={value} out of normalized range [0, 1023]")
        if seq in seen_seq:
            raise ContractError(f"line {lineno}: duplicate seq {seq} in session")
        seen_seq.add(seq)
        seqs.append(seq)
        if prev_observed is not None and observed < prev_observed:
            raise ContractError(
                f"line {lineno}: observed_ms {observed} goes backwards (previous {prev_observed})"
            )
        prev_observed = observed
        if observed > capture_end:
            raise ContractError(f"line {lineno}: observed_ms {observed} after capture_end_ms {capture_end}")

    # Expected-incident manifest: labels only, never computed here.
    if type(expected.get("schema_version")) is not int or expected["schema_version"] != 1:
        raise ContractError("expected.json: unsupported schema_version")
    if expected.get("session_id") != session_id:
        raise ContractError("expected.json: session_id does not match manifest")
    if expected.get("trace_sha256") != sha:
        raise ContractError("expected.json: trace_sha256 does not match events.csv")
    config = expected.get("config")
    if not isinstance(config, dict):
        raise ContractError("expected.json: config must be an object")
    for key in ("stall_ms", "flatline_samples", "window_samples"):
        _check_int(f"config.{key}", config.get(key), 1, MAX_INT)
    incidents = expected.get("incidents")
    if not isinstance(incidents, list):
        raise ContractError("expected.json: incidents must be a list")
    for i, inc in enumerate(incidents):
        if not isinstance(inc, dict) or inc.get("type") not in ("stall", "flatline"):
            raise ContractError(f"expected.json: incidents[{i}].type must be stall or flatline")
        start = _check_int(f"incidents[{i}].start_ms", inc.get("start_ms"), 0, MAX_INT)
        end = _check_int(f"incidents[{i}].end_ms", inc.get("end_ms"), 0, MAX_INT)
        if end < start:
            raise ContractError(f"expected.json: incidents[{i}] end_ms < start_ms")
        if not isinstance(inc.get("open_at_end"), bool):
            raise ContractError(f"expected.json: incidents[{i}].open_at_end must be a boolean")

    missing, missing_count = missing_seqs(seqs)
    return {
        "session_id": session_id,
        "device_id": device_id,
        "source": source,
        "sample_period_ms": period,
        "capture_end_ms": capture_end,
        "rows": len(rows) - 1,
        "sha256": sha,
        "seq_min": min(seqs) if seqs else None,
        "seq_max": max(seqs) if seqs else None,
        "seq_missing": missing,
        "seq_missing_count": missing_count,
        "incidents": incidents,
    }


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 1:
        print("usage: python -m tracerelay.contracts <fixture-dir>", file=sys.stderr)
        return 2
    try:
        s = validate_fixture(Path(argv[0]))
    except ContractError as exc:
        print(f"INVALID: {exc}")
        return 2
    print(f"events.csv     : {s['rows']} rows, sha256 {s['sha256'][:8]}…{s['sha256'][-4:]}")
    print(
        f"manifest.json  : OK (session {s['session_id']}, source {s['source']}, "
        f"period {s['sample_period_ms']} ms, capture_end {s['capture_end_ms']} ms)"
    )
    if s["seq_min"] is not None:
        print(
            f"sequence       : seq {s['seq_min']}..{s['seq_max']}, "
            f"{s['seq_missing_count']} missing within bounds"
            + (
                f" (first {len(s['seq_missing'])} listed)"
                if s["seq_missing_count"] > len(s["seq_missing"])
                else ""
            )
        )
    print(f"expected.json  : OK ({len(s['incidents'])} incident(s))")
    for inc in s["incidents"]:
        state = "open at end" if inc["open_at_end"] else "closed"
        print(f"  - {inc['type']} {inc['start_ms']}-{inc['end_ms']} ms ({state})")
    print("trace hash     : events.csv == manifest == expected")
    print("RESULT: VALID")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
