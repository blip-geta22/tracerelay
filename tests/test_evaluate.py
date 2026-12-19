"""Day 9 evaluation tests: label construction and a tiny end-to-end
run against the built C++ binary (skipped if not built)."""
import random
from pathlib import Path

import pytest

from tracerelay.evaluate import evaluate, generate_session

BINARY = Path("build/tracerelay-replay")


def test_generated_session_labels():
    csv_text, capture_end, labels = generate_session(random.Random(7), "s-1")
    assert capture_end == 60000
    assert len(labels) == 4
    assert sorted(inc["type"] for inc in labels) == [
        "flatline", "flatline", "stall", "stall"]
    for inc in labels:
        assert inc["end_ms"] > inc["start_ms"]
        assert inc["open_at_end"] is False
    rows = csv_text.strip().splitlines()
    assert rows[0].startswith("session_id,")
    # Dropped stall samples are missing rows, so fewer than 600.
    assert 580 < len(rows) - 1 < 600


def test_generated_session_deterministic():
    a = generate_session(random.Random(42), "s-1")
    b = generate_session(random.Random(42), "s-1")
    assert a == b


@pytest.mark.skipif(not BINARY.exists(), reason="C++ binary not built")
def test_evaluate_tiny_end_to_end():
    result = evaluate(BINARY, seed=99, validation_sessions=3,
                      test_sessions=4)
    assert result["chosen_stall_ms"] in (250, 300, 350, 450, 700)
    test = result["test_chosen"]
    assert test["labels"] == 16
    assert test["precision"] == 1.0
    assert test["recall"] == 1.0
    # A 700 ms threshold misses short dropouts: recall must drop.
    assert result["test_degraded_stall_700"]["recall"] < 1.0
