"""Robustness tests for the fixture contract validator.

Two things are pinned here:

1. A huge seq gap must not blow up memory. seq is allowed up to
   2**31 - 1, so enumerating every missing seq in [min, max] would
   allocate billions of entries for a two-row fixture. The validator
   reports the exact missing count and caps the listed seqs.

2. Seeded random mutations of a resealed fixture must never crash the
   validator with anything other than ContractError. Resealing (fixing
   the sha256 in manifest/expected after mutating events.csv) matters:
   without it every mutation dies at the hash check and the deeper
   structural rules never get exercised.
"""
import hashlib
import json
import random
import shutil
import time
from pathlib import Path

import pytest

from tracerelay.contracts import (
    MAX_INT,
    MAX_MISSING_LISTED,
    ContractError,
    missing_seqs,
    validate_fixture,
)

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "fixtures" / "golden"


@pytest.fixture()
def fixture(tmp_path):
    dst = tmp_path / "golden"
    shutil.copytree(GOLDEN, dst)
    return dst


def rehash(fixture: Path):
    sha = hashlib.sha256((fixture / "events.csv").read_bytes()).hexdigest()
    for name, key in (("manifest.json", "events_sha256"),
                      ("expected.json", "trace_sha256")):
        data = json.loads((fixture / name).read_text())
        data[key] = sha
        (fixture / name).write_text(json.dumps(data, indent=2) + "\n")


def test_missing_seqs_exact_for_small_gaps():
    assert missing_seqs([]) == ([], 0)
    assert missing_seqs([5]) == ([], 0)
    assert missing_seqs([0, 1, 2, 6, 7, 8]) == ([3, 4, 5], 3)
    # Order and duplicates in the input do not matter.
    assert missing_seqs([8, 0, 6, 2, 1, 7, 6]) == ([3, 4, 5], 3)


def test_missing_seqs_caps_list_but_counts_exactly():
    listed, count = missing_seqs([0, MAX_INT])
    assert count == MAX_INT - 1
    assert len(listed) == MAX_MISSING_LISTED
    assert listed[0] == 1
    assert listed[-1] == MAX_MISSING_LISTED


def test_huge_seq_gap_validates_fast(fixture):
    text = (fixture / "events.csv").read_text().replace(
        ",8,800,800,220", f",{MAX_INT},800,800,220"
    )
    (fixture / "events.csv").write_text(text)
    rehash(fixture)
    start = time.monotonic()
    summary = validate_fixture(fixture)
    assert time.monotonic() - start < 2.0
    # Present seqs: 0,1,2,6,7,MAX_INT -> missing 3,4,5 plus 8..MAX_INT-1.
    assert summary["seq_missing_count"] == 3 + (MAX_INT - 8)
    assert len(summary["seq_missing"]) == MAX_MISSING_LISTED
    assert summary["seq_missing"][:3] == [3, 4, 5]


def _mutate_csv(text: str, rng: random.Random) -> str:
    lines = text.splitlines()
    op = rng.randrange(6)
    if op == 0 and len(lines) > 2:  # drop a data row
        del lines[rng.randrange(1, len(lines))]
    elif op == 1 and len(lines) > 1:  # duplicate a data row
        i = rng.randrange(1, len(lines))
        lines.insert(i, lines[i])
    elif op == 2 and len(lines) > 2:  # swap two data rows
        i, j = rng.sample(range(1, len(lines)), 2)
        lines[i], lines[j] = lines[j], lines[i]
    elif op == 3:  # replace a random character
        flat = list("\n".join(lines))
        i = rng.randrange(len(flat))
        flat[i] = rng.choice("0123456789,-.eE+ abcXYZ_")
        return "".join(flat) + "\n"
    elif op == 4 and len(lines) > 1:  # truncate a field
        i = rng.randrange(1, len(lines))
        fields = lines[i].split(",")
        fields[rng.randrange(len(fields))] = rng.choice(
            ["", "-1", "1.5", "99999999999999999999", "0x10", " 7", "7 "]
        )
        lines[i] = ",".join(fields)
    elif len(lines) > 1:  # extra or missing column
        i = rng.randrange(1, len(lines))
        lines[i] = lines[i] + ",extra" if rng.random() < 0.5 else lines[i].rsplit(",", 1)[0]
    return "\n".join(lines) + "\n"


def test_seeded_csv_mutations_never_crash(fixture):
    original = (GOLDEN / "events.csv").read_text()
    rng = random.Random(20261227)
    accepted = rejected = 0
    for _ in range(300):
        (fixture / "events.csv").write_text(_mutate_csv(original, rng))
        rehash(fixture)
        try:
            validate_fixture(fixture)
            accepted += 1
        except ContractError:
            rejected += 1
        # Any other exception type fails the test: the validator's
        # contract is "summary or ContractError", never a crash.
    # Both outcomes must actually occur, or the mutations are not
    # exercising anything (e.g. everything dying at the hash check).
    assert accepted > 0
    assert rejected > 0


@pytest.mark.parametrize(
    "name,key,value",
    [
        ("manifest.json", "schema_version", "1"),
        ("manifest.json", "schema_version", True),
        ("manifest.json", "sample_period_ms", 0),
        ("manifest.json", "sample_period_ms", 1.5),
        ("manifest.json", "capture_end_ms", -1),
        ("manifest.json", "source", "usb"),
        ("manifest.json", "session_id", ""),
        ("manifest.json", "session_id", "has space"),
        ("manifest.json", "events_sha256", "XYZ"),
        ("expected.json", "incidents", {}),
        ("expected.json", "config", []),
    ],
)
def test_manifest_type_mutations_rejected(fixture, name, key, value):
    data = json.loads((fixture / name).read_text())
    data[key] = value
    (fixture / name).write_text(json.dumps(data, indent=2) + "\n")
    with pytest.raises(ContractError):
        validate_fixture(fixture)
