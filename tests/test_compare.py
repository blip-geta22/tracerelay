import json
from pathlib import Path

import pytest

from tracerelay.compare import CompareError, compare, load_expected, main, match

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "fixtures" / "golden"

EXPECTED = load_expected(GOLDEN / "expected.json")


def report(incidents, stall_ms=300, sha=None):
    return {
        "status": "ok",
        "event_count": 6,
        "capture_end_ms": 1000,
        "trace_sha256": EXPECTED["trace_sha256"] if sha is None else sha,
        "config": {"stall_ms": stall_ms, "flatline_samples": 4, "window_samples": 3},
        "incidents": incidents,
    }


GOLDEN_INCIDENT = {"type": "stall", "start_ms": 500, "end_ms": 600,
                   "open_at_end": False}
BASELINE = report([GOLDEN_INCIDENT])


def test_identical_candidate_passes():
    code, diff = compare(EXPECTED, BASELINE, report([GOLDEN_INCIDENT]))
    assert code == 0 and diff["status"] == "pass"
    assert diff["candidate"]["precision"] == 1.0
    assert diff["candidate"]["recall"] == 1.0


def test_candidate_stall_450_misses_and_fails():
    # The spec's intentional failure: stall_ms=450 misses the golden
    # stall, so the gate must exit 1, not pass.
    code, diff = compare(EXPECTED, BASELINE, report([], stall_ms=450))
    assert code == 1 and diff["status"] == "regression"
    assert diff["misses"] == [GOLDEN_INCIDENT]


def test_false_alarm_fails_with_zero_budget():
    extra = {"type": "flatline", "start_ms": 700, "end_ms": 800,
             "open_at_end": False}
    code, diff = compare(EXPECTED, BASELINE, report([GOLDEN_INCIDENT, extra]))
    assert code == 1
    assert diff["false_alarms"] == [extra]
    # Same candidate passes if the budget explicitly allows one.
    code, _ = compare(EXPECTED, BASELINE, report([GOLDEN_INCIDENT, extra]),
                      false_alarm_budget=1)
    assert code == 0


def test_bad_baseline_is_exit_2_never_a_pass():
    bad_baseline = report([])
    code, diff = compare(EXPECTED, bad_baseline, report([GOLDEN_INCIDENT]))
    assert code == 2 and diff["status"] == "invalid_baseline"


def test_baseline_config_must_be_reference_rules():
    with pytest.raises(CompareError, match="baseline config"):
        compare(EXPECTED, report([GOLDEN_INCIDENT], stall_ms=450),
                report([GOLDEN_INCIDENT]))


def test_trace_hash_mismatch_rejected():
    with pytest.raises(CompareError, match="trace_sha256"):
        compare(EXPECTED, BASELINE, report([GOLDEN_INCIDENT], sha="0" * 64))


def test_delay_regression_fails():
    # Candidate alerts 50 ms later than baseline: within the 100 ms
    # match tolerance, but the strict delay budget is 0.
    late = dict(GOLDEN_INCIDENT, start_ms=550)
    code, diff = compare(EXPECTED, BASELINE, report([late], stall_ms=350))
    assert code == 1
    assert diff["delay_regressions"][0]["regression_ms"] == 50
    code, _ = compare(EXPECTED, BASELINE, report([late], stall_ms=350),
                      delay_regression_budget_ms=50)
    assert code == 0


def test_matching_is_one_to_one():
    dup = [GOLDEN_INCIDENT, dict(GOLDEN_INCIDENT)]
    matches, misses, false_alarms = match([GOLDEN_INCIDENT], dup, 100)
    assert len(matches) == 1 and misses == [] and len(false_alarms) == 1


def test_match_requires_same_type_and_open_flag():
    wrong_type = dict(GOLDEN_INCIDENT, type="flatline")
    _, misses, false_alarms = match([GOLDEN_INCIDENT], [wrong_type], 100)
    assert len(misses) == 1 and len(false_alarms) == 1
    wrong_open = dict(GOLDEN_INCIDENT, open_at_end=True)
    _, misses, _ = match([GOLDEN_INCIDENT], [wrong_open], 100)
    assert len(misses) == 1


def _write(tmp_path, name, payload):
    path = tmp_path / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


def _report_json(incidents, stall_ms=300):
    data = report(incidents, stall_ms=stall_ms)
    data["schema_version"] = 1
    data["impl"] = "reference"
    return data


def test_cli_exit_codes(tmp_path):
    baseline = _write(tmp_path, "baseline.json", _report_json([GOLDEN_INCIDENT]))
    good = _write(tmp_path, "good.json", _report_json([GOLDEN_INCIDENT]))
    bad = _write(tmp_path, "bad.json", _report_json([], stall_ms=450))
    out = tmp_path / "diff.json"
    expected = str(GOLDEN / "expected.json")
    assert main(["--expected", expected, "--baseline", baseline,
                 "--candidate", good, "--output", str(out)]) == 0
    assert json.loads(out.read_text())["status"] == "pass"
    assert main(["--expected", expected, "--baseline", baseline,
                 "--candidate", bad]) == 1
    assert main(["--expected", expected, "--baseline", bad,
                 "--candidate", good]) == 2  # baseline config/rules invalid
    assert main(["--expected", expected, "--baseline", baseline,
                 "--candidate", str(tmp_path / "missing.json")]) == 2


def test_cli_invalid_json_is_exit_2(tmp_path):
    baseline = _write(tmp_path, "baseline.json", _report_json([GOLDEN_INCIDENT]))
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert main(["--expected", str(GOLDEN / "expected.json"),
                 "--baseline", baseline, "--candidate", str(broken)]) == 2
