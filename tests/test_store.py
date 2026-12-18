import hashlib

import pytest

from tracerelay.contracts import validate_fixture
from tracerelay.store import ConflictError, NotFoundError, Store, StoreError

GOLDEN_EVENTS = [
    {"seq": 0, "device_elapsed_ms": 0, "observed_ms": 0, "value": 100},
    {"seq": 1, "device_elapsed_ms": 100, "observed_ms": 100, "value": 110},
    {"seq": 2, "device_elapsed_ms": 200, "observed_ms": 200, "value": 120},
    {"seq": 6, "device_elapsed_ms": 600, "observed_ms": 600, "value": 200},
    {"seq": 7, "device_elapsed_ms": 700, "observed_ms": 700, "value": 210},
    {"seq": 8, "device_elapsed_ms": 800, "observed_ms": 800, "value": 220},
]


@pytest.fixture()
def store(tmp_path):
    with Store(tmp_path / "test.db") as s:
        yield s


def make_session(store):
    session, created = store.create_session(
        "golden-stall-001", "synthetic-001", "synthetic", 100)
    assert created
    return session


def test_create_session_idempotent_and_conflicting_reuse(store):
    make_session(store)
    _, created = store.create_session(
        "golden-stall-001", "synthetic-001", "synthetic", 100)
    assert created is False
    with pytest.raises(ConflictError):
        store.create_session("golden-stall-001", "other-device", "synthetic", 100)


def test_ingest_then_exact_retry_is_duplicate_not_second_row(store):
    make_session(store)
    assert store.add_events("golden-stall-001", GOLDEN_EVENTS) == {
        "inserted": 6, "duplicates": 0}
    # Simulated lost acknowledgement: client retries the same batch.
    assert store.add_events("golden-stall-001", GOLDEN_EVENTS) == {
        "inserted": 0, "duplicates": 6}
    store.finalize("golden-stall-001", 1000)
    assert store.manifest("golden-stall-001")["event_count"] == 6


def test_conflicting_seq_rejects_entire_batch(store):
    make_session(store)
    store.add_events("golden-stall-001", GOLDEN_EVENTS[:2])
    conflict = dict(GOLDEN_EVENTS[1], value=999)
    new_event = GOLDEN_EVENTS[2]
    with pytest.raises(ConflictError):
        store.add_events("golden-stall-001", [new_event, conflict])
    # Rollback: the valid new event in the same batch was not kept.
    store.finalize("golden-stall-001", 1000)
    assert store.manifest("golden-stall-001")["event_count"] == 2


def test_conflicting_repeat_inside_one_batch(store):
    make_session(store)
    with pytest.raises(ConflictError):
        store.add_events("golden-stall-001",
                         [GOLDEN_EVENTS[0], dict(GOLDEN_EVENTS[0], value=101)])
    assert store.add_events("golden-stall-001", [GOLDEN_EVENTS[0]])["inserted"] == 1


def test_exact_repeat_inside_one_batch_counts_duplicate(store):
    make_session(store)
    result = store.add_events(
        "golden-stall-001", [GOLDEN_EVENTS[0], GOLDEN_EVENTS[0]])
    assert result == {"inserted": 1, "duplicates": 1}


def test_invalid_events_rejected(store):
    make_session(store)
    for bad in (
        dict(GOLDEN_EVENTS[0], value=1024),
        dict(GOLDEN_EVENTS[0], seq=-1),
        dict(GOLDEN_EVENTS[0], seq=True),
        {k: v for k, v in GOLDEN_EVENTS[0].items() if k != "value"},
        dict(GOLDEN_EVENTS[0], extra=1),
    ):
        with pytest.raises(StoreError):
            store.add_events("golden-stall-001", [bad])


def test_backwards_observed_rejected_but_late_seq_can_fill_gap(store):
    make_session(store)
    store.add_events("golden-stall-001", [GOLDEN_EVENTS[0], GOLDEN_EVENTS[3]])
    # Seq 1 arrives late (observed 700): fills the gap, clock fine.
    late = {"seq": 1, "device_elapsed_ms": 100, "observed_ms": 700, "value": 110}
    assert store.add_events("golden-stall-001", [late])["inserted"] == 1
    # A new row claiming arrival before what was already seen: no.
    backwards = {"seq": 2, "device_elapsed_ms": 200, "observed_ms": 650,
                 "value": 120}
    with pytest.raises(StoreError, match="backwards"):
        store.add_events("golden-stall-001", [backwards])


def test_seal_rules(store):
    make_session(store)
    store.add_events("golden-stall-001", GOLDEN_EVENTS)
    with pytest.raises(ConflictError):
        store.export_csv("golden-stall-001")  # unsealed export refused
    with pytest.raises(StoreError):
        store.finalize("golden-stall-001", 700)  # before last observed 800
    session = store.finalize("golden-stall-001", 1000)
    assert session["sealed"]
    assert store.finalize("golden-stall-001", 1000)["sealed"]  # repeat harmless
    with pytest.raises(ConflictError):
        store.finalize("golden-stall-001", 1100)  # different end: conflict
    with pytest.raises(ConflictError):
        store.add_events("golden-stall-001", [GOLDEN_EVENTS[0]])  # sealed


def test_missing_session(store):
    with pytest.raises(NotFoundError):
        store.add_events("nope", GOLDEN_EVENTS)
    with pytest.raises(NotFoundError):
        store.export_csv("nope")


def test_export_matches_golden_fixture_bytes(store, tmp_path):
    make_session(store)
    store.add_events("golden-stall-001", GOLDEN_EVENTS)
    store.finalize("golden-stall-001", 1000)
    raw = store.export_csv("golden-stall-001")
    manifest = store.manifest("golden-stall-001")
    assert manifest["events_sha256"] == hashlib.sha256(raw).hexdigest()
    assert manifest["seq_missing_within_bounds"] == [3, 4, 5]
    # Same bytes as the committed golden fixture, and the export
    # passes the Day 1 contract validator as a sealed fixture.
    from pathlib import Path
    golden = Path(__file__).resolve().parents[1] / "fixtures" / "golden"
    assert raw == (golden / "events.csv").read_bytes()
    out = tmp_path / "exported"
    out.mkdir()
    (out / "events.csv").write_bytes(raw)
    import json
    (out / "manifest.json").write_text(json.dumps({
        k: manifest[k] for k in (
            "schema_version", "session_id", "device_id", "source",
            "sample_period_ms", "capture_end_ms", "events_sha256")
    }))
    (out / "expected.json").write_bytes((golden / "expected.json").read_bytes())
    assert validate_fixture(out)["rows"] == 6


def test_restart_exports_identically(tmp_path):
    db = tmp_path / "restart.db"
    with Store(db) as s:
        make_session(s)
        s.add_events("golden-stall-001", GOLDEN_EVENTS)
        s.finalize("golden-stall-001", 1000)
        first = s.export_csv("golden-stall-001")
    with Store(db) as s:  # reopen against the sealed fixture
        assert s.export_csv("golden-stall-001") == first
