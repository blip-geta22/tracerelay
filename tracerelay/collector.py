"""Seeded fixture generator (synthetic source).

Writes the golden fixture deterministically. The expected incident
below is a hand-written label: last sample before the gap is at
200 ms, stall_ms is 300, so the stall opens at 200 + 300 = 500 ms
and the sample at 600 ms closes it. No code here detects incidents.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

SESSION_ID = "golden-stall-001"
DEVICE_ID = "synthetic-001"
SAMPLE_PERIOD_MS = 100
CAPTURE_END_MS = 1000
# (seq, observed_ms, value). Seq 3-5 are lost samples during the gap.
EVENTS = [
    (0, 0, 100),
    (1, 100, 110),
    (2, 200, 120),
    (6, 600, 200),
    (7, 700, 210),
    (8, 800, 220),
]
CONFIG = {"stall_ms": 300, "flatline_samples": 4, "window_samples": 3}
# Hand-written label, not computed by any detector.
EXPECTED_INCIDENTS = [
    {"type": "stall", "start_ms": 500, "end_ms": 600, "open_at_end": False}
]


def render_events_csv() -> bytes:
    lines = ["session_id,device_id,seq,device_elapsed_ms,observed_ms,value"]
    for seq, observed, value in EVENTS:
        # Synthetic source: device clock equals collector observation.
        lines.append(f"{SESSION_ID},{DEVICE_ID},{seq},{observed},{observed},{value}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def write_fixture(out_dir: Path) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    raw = render_events_csv()
    sha = hashlib.sha256(raw).hexdigest()
    (out_dir / "events.csv").write_bytes(raw)
    manifest = {
        "schema_version": 1,
        "session_id": SESSION_ID,
        "device_id": DEVICE_ID,
        "source": "synthetic",
        "sample_period_ms": SAMPLE_PERIOD_MS,
        "capture_end_ms": CAPTURE_END_MS,
        "events_sha256": sha,
    }
    expected = {
        "schema_version": 1,
        "session_id": SESSION_ID,
        "trace_sha256": sha,
        "config": CONFIG,
        "incidents": EXPECTED_INCIDENTS,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (out_dir / "expected.json").write_text(json.dumps(expected, indent=2) + "\n", encoding="utf-8")
    (out_dir / "rules.conf").write_text(
        "".join(f"{k}={v}\n" for k, v in CONFIG.items()), encoding="utf-8"
    )
    return out_dir


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 1:
        print("usage: python -m tracerelay.collector <output-dir>", file=sys.stderr)
        return 2
    out = write_fixture(Path(argv[0]))
    print(f"wrote golden fixture to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
