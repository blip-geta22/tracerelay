import hashlib
import json
import shutil
from pathlib import Path

import pytest

from tracerelay import collector
from tracerelay.contracts import ContractError, main, validate_fixture

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "fixtures" / "golden"


@pytest.fixture()
def fixture(tmp_path):
    dst = tmp_path / "golden"
    shutil.copytree(GOLDEN, dst)
    return dst


def rehash(fixture: Path):
    """Re-seal a tampered fixture so only the intended error remains."""
    sha = hashlib.sha256((fixture / "events.csv").read_bytes()).hexdigest()
    for name, key in (("manifest.json", "events_sha256"), ("expected.json", "trace_sha256")):
        data = json.loads((fixture / name).read_text())
        data[key] = sha
        (fixture / name).write_text(json.dumps(data, indent=2) + "\n")


def test_golden_fixture_valid():
    s = validate_fixture(GOLDEN)
    assert s["rows"] == 6
    assert s["seq_missing"] == [3, 4, 5]
    assert s["incidents"] == [
        {"type": "stall", "start_ms": 500, "end_ms": 600, "open_at_end": False}
    ]


def test_cli_exit_zero(capsys):
    assert main([str(GOLDEN)]) == 0
    assert "RESULT: VALID" in capsys.readouterr().out


def test_tampered_value_breaks_hash(fixture):
    text = (fixture / "events.csv").read_text().replace(",220\n", ",221\n")
    (fixture / "events.csv").write_text(text)
    with pytest.raises(ContractError, match="sha256 does not match"):
        validate_fixture(fixture)
    assert main([str(fixture)]) == 2


def test_backwards_observed_rejected(fixture):
    lines = (fixture / "events.csv").read_text().splitlines()
    lines[3], lines[4] = lines[4], lines[3]  # 600 row before 200 row
    (fixture / "events.csv").write_text("\n".join(lines) + "\n")
    rehash(fixture)
    with pytest.raises(ContractError, match="goes backwards"):
        validate_fixture(fixture)


def test_duplicate_seq_rejected(fixture):
    text = (fixture / "events.csv").read_text().replace(",6,600,600,", ",2,600,600,")
    (fixture / "events.csv").write_text(text)
    rehash(fixture)
    with pytest.raises(ContractError, match="duplicate seq"):
        validate_fixture(fixture)


@pytest.mark.parametrize(
    "old,new,match",
    [
        (",0,0,0,100", ",00,0,0,100", "canonical"),
        (",800,800,220", ",800,800,1024", "out of normalized range"),
        ("golden-stall-001,synthetic-001,0", "other-session,synthetic-001,0", "session_id"),
    ],
)
def test_bad_rows_rejected(fixture, old, new, match):
    (fixture / "events.csv").write_text(
        (fixture / "events.csv").read_text().replace(old, new, 1)
    )
    rehash(fixture)
    with pytest.raises(ContractError, match=match):
        validate_fixture(fixture)


def test_crlf_rejected(fixture):
    raw = (fixture / "events.csv").read_bytes().replace(b"\n", b"\r\n")
    (fixture / "events.csv").write_bytes(raw)
    rehash(fixture)
    with pytest.raises(ContractError, match="LF line endings"):
        validate_fixture(fixture)


def test_collector_regenerates_committed_fixture(tmp_path):
    out = collector.write_fixture(tmp_path / "regen")
    for name in ("events.csv", "manifest.json", "expected.json", "rules.conf"):
        assert (out / name).read_bytes() == (GOLDEN / name).read_bytes(), name
    assert validate_fixture(out)["rows"] == 6
