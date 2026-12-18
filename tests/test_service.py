import json

import pytest

from tracerelay.service import ServiceConfig, handle_request
from tracerelay.store import Store
from test_store import GOLDEN_EVENTS

INGEST = {"authorization": "Bearer ingest-secret"}
OPERATOR = {"authorization": "Bearer operator-secret"}


@pytest.fixture()
def store(tmp_path):
    with Store(tmp_path / "svc.db") as s:
        yield s


@pytest.fixture()
def config():
    return ServiceConfig(
        ingest_tokens={"synthetic-001": "ingest-secret"},
        operator_token="operator-secret",
    )


def call(store, config, method, path, headers=None, payload=None, raw=None):
    body = raw if raw is not None else (
        json.dumps(payload).encode() if payload is not None else b"")
    status, content_type, data = handle_request(
        store, config, method, path, headers or {}, body)
    parsed = json.loads(data) if content_type == "application/json" else data
    return status, parsed


def create(store, config, headers=INGEST):
    return call(store, config, "POST", "/v1/sessions", headers, {
        "session_id": "golden-stall-001", "device_id": "synthetic-001",
        "source": "synthetic", "sample_period_ms": 100,
    })


def test_healthz_no_auth(store, config):
    status, body = call(store, config, "GET", "/healthz")
    assert status == 200 and body == {"status": "ok"}


def test_full_flow_create_ingest_seal_export(store, config):
    status, _ = create(store, config)
    assert status == 201
    status, _ = create(store, config)  # identical repeat
    assert status == 200

    status, body = call(store, config, "POST",
                        "/v1/sessions/golden-stall-001/events", INGEST,
                        {"events": GOLDEN_EVENTS})
    assert status == 200 and body == {"inserted": 6, "duplicates": 0}
    # Retry after a simulated lost acknowledgement: no second rows.
    status, body = call(store, config, "POST",
                        "/v1/sessions/golden-stall-001/events", INGEST,
                        {"events": GOLDEN_EVENTS})
    assert status == 200 and body == {"inserted": 0, "duplicates": 6}

    # Unsealed export refused.
    status, _ = call(store, config, "GET",
                     "/v1/sessions/golden-stall-001/export", OPERATOR)
    assert status == 409

    status, body = call(store, config, "POST",
                        "/v1/sessions/golden-stall-001/finalize", INGEST,
                        {"capture_end_ms": 1000})
    assert status == 200 and body["session"]["sealed"] is True

    status, csv_bytes = call(store, config, "GET",
                             "/v1/sessions/golden-stall-001/export", OPERATOR)
    assert status == 200
    assert csv_bytes.decode().splitlines()[1].endswith(",0,0,0,100")

    status, manifest = call(store, config, "GET",
                            "/v1/sessions/golden-stall-001/manifest", OPERATOR)
    assert status == 200
    assert manifest["event_count"] == 6
    assert manifest["seq_missing_within_bounds"] == [3, 4, 5]


def test_auth_statuses(store, config):
    # Missing credentials: 401. Wrong token: 401.
    assert create(store, config, headers={})[0] == 401
    assert create(store, config,
                  headers={"authorization": "Bearer nope"})[0] == 401
    # Operator token used for ingest: known credential, wrong scope.
    assert create(store, config, headers=OPERATOR)[0] == 403
    # Ingest token used for export: 403.
    create(store, config)
    status, _ = call(store, config, "GET",
                     "/v1/sessions/golden-stall-001/export", INGEST)
    assert status == 403
    # Ingest token for a different device: 403.
    status, _ = call(store, config, "POST", "/v1/sessions", INGEST, {
        "session_id": "s2", "device_id": "other-device",
        "source": "synthetic", "sample_period_ms": 100,
    })
    assert status == 403


def test_conflicts_and_validation(store, config):
    create(store, config)
    # Conflicting session reuse: 409.
    status, _ = call(store, config, "POST", "/v1/sessions", INGEST, {
        "session_id": "golden-stall-001", "device_id": "synthetic-001",
        "source": "arduino", "sample_period_ms": 100,
    })
    assert status == 409
    # Missing session: 404.
    status, _ = call(store, config, "POST", "/v1/sessions/nope/events",
                     INGEST, {"events": GOLDEN_EVENTS})
    assert status == 404
    # Invalid event: 422, nothing written.
    bad = [dict(GOLDEN_EVENTS[0], value=5000)]
    status, _ = call(store, config, "POST",
                     "/v1/sessions/golden-stall-001/events", INGEST,
                     {"events": bad})
    assert status == 422
    # Conflicting payload for a stored seq: 409.
    call(store, config, "POST", "/v1/sessions/golden-stall-001/events",
         INGEST, {"events": GOLDEN_EVENTS[:1]})
    status, _ = call(store, config, "POST",
                     "/v1/sessions/golden-stall-001/events", INGEST,
                     {"events": [dict(GOLDEN_EVENTS[0], value=101)]})
    assert status == 409
    # Unknown field and malformed JSON: 422.
    status, _ = call(store, config, "POST", "/v1/sessions", INGEST,
                     {"session_id": "x", "bogus": 1})
    assert status == 422
    status, _ = call(store, config, "POST", "/v1/sessions", INGEST,
                     raw=b"{not json")
    assert status == 422


def test_size_limits(store, config):
    create(store, config)
    # Oversized body: 413 before JSON decoding.
    status, _ = call(store, config, "POST",
                     "/v1/sessions/golden-stall-001/events", INGEST,
                     raw=b"x" * (config.max_body_bytes + 1))
    assert status == 413
    # Batch over the event cap: 422.
    big = [dict(GOLDEN_EVENTS[0], seq=i, observed_ms=i * 100,
                device_elapsed_ms=i * 100)
           for i in range(config.max_events_per_batch + 1)]
    status, _ = call(store, config, "POST",
                     "/v1/sessions/golden-stall-001/events", INGEST,
                     {"events": big})
    assert status == 422


def test_append_after_seal_and_duplicate_finalize(store, config):
    create(store, config)
    call(store, config, "POST", "/v1/sessions/golden-stall-001/events",
         INGEST, {"events": GOLDEN_EVENTS})
    call(store, config, "POST", "/v1/sessions/golden-stall-001/finalize",
         INGEST, {"capture_end_ms": 1000})
    status, _ = call(store, config, "POST",
                     "/v1/sessions/golden-stall-001/events", INGEST,
                     {"events": GOLDEN_EVENTS})
    assert status == 409  # no writes after sealing, even retries
    status, _ = call(store, config, "POST",
                     "/v1/sessions/golden-stall-001/finalize", INGEST,
                     {"capture_end_ms": 1000})
    assert status == 200  # identical repeat harmless
    status, _ = call(store, config, "POST",
                     "/v1/sessions/golden-stall-001/finalize", INGEST,
                     {"capture_end_ms": 2000})
    assert status == 409


def test_local_only_demo_mode_without_tokens(store):
    config = ServiceConfig()  # no tokens: explicit local-only mode
    assert create(store, config, headers={})[0] == 201


def test_fastapi_adapter_same_contract(store, config):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from tracerelay.service import create_fastapi_app

    client = TestClient(create_fastapi_app(store, config))
    assert client.get("/healthz").json() == {"status": "ok"}
    resp = client.post("/v1/sessions", headers=INGEST, json={
        "session_id": "golden-stall-001", "device_id": "synthetic-001",
        "source": "synthetic", "sample_period_ms": 100,
    })
    assert resp.status_code == 201
    resp = client.post("/v1/sessions/golden-stall-001/events",
                       headers=INGEST, json={"events": GOLDEN_EVENTS})
    assert resp.json() == {"inserted": 6, "duplicates": 0}
    resp = client.get("/v1/sessions/golden-stall-001/export", headers=INGEST)
    assert resp.status_code == 403
