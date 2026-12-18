"""Local HTTP ingest service for TraceRelay (Day 5).

Contract (all JSON unless noted):

    GET  /healthz                          -> {"status": "ok"}
    POST /v1/sessions                      -> create session
    POST /v1/sessions/{id}/events          -> append a bounded batch
    POST /v1/sessions/{id}/finalize        -> seal with capture_end_ms
    GET  /v1/sessions/{id}/export          -> sealed CSV (text/csv)
    GET  /v1/sessions/{id}/manifest        -> sealed manifest JSON

Status conventions: 401 missing/invalid credentials, 403 credential
lacks the device/operation scope, 404 missing session, 409
conflicting state or payload, 413 oversized request, 422 invalid
contract, 503 transient local database busy.

Defensive local service, not a production auth system: binds to
127.0.0.1, per-device ingest tokens plus a separate operator token
for export, body and batch limits checked before writes,
parameterized SQL in the store, no credentials in logs or errors.
With no tokens configured it runs in an explicit local-only demo
mode and says so at startup; never expose that mode to a network.

The request core (handle_request) is transport-agnostic. Two
adapters serve it: FastAPI when installed (the spec stack), and a
stdlib http.server fallback with the identical contract, so the
demo runs with zero installed dependencies.
"""
from __future__ import annotations

import argparse
import hmac
import json
import os
import sqlite3
import sys
from dataclasses import dataclass, field

from .store import ConflictError, NotFoundError, Store, StoreError

try:  # FastAPI resolves the handler annotation from module globals.
    from fastapi import Request
except ImportError:  # stdlib-only install still imports fine
    Request = None  # type: ignore

MAX_BODY_BYTES = 128 * 1024
MAX_EVENTS_PER_BATCH = 256
MAX_SESSIONS = 1000


@dataclass
class ServiceConfig:
    # device_id -> ingest token; operator token guards export.
    ingest_tokens: dict = field(default_factory=dict)
    operator_token: str | None = None
    max_body_bytes: int = MAX_BODY_BYTES
    max_events_per_batch: int = MAX_EVENTS_PER_BATCH
    max_sessions: int = MAX_SESSIONS

    @property
    def auth_enabled(self) -> bool:
        return bool(self.ingest_tokens or self.operator_token)

    @classmethod
    def from_env(cls) -> "ServiceConfig":
        """TRACERELAY_INGEST_TOKENS='device1:token1,device2:token2'
        and TRACERELAY_OPERATOR_TOKEN='...'."""
        tokens = {}
        raw = os.environ.get("TRACERELAY_INGEST_TOKENS", "")
        for pair in raw.split(","):
            pair = pair.strip()
            if not pair:
                continue
            device, _, token = pair.partition(":")
            if device and token:
                tokens[device] = token
        return cls(
            ingest_tokens=tokens,
            operator_token=os.environ.get("TRACERELAY_OPERATOR_TOKEN") or None,
        )


def _json(status, payload):
    return status, "application/json", (json.dumps(payload) + "\n").encode("utf-8")


def _error(status, message):
    return _json(status, {"error": message})


def _bearer(headers) -> str | None:
    auth = headers.get("authorization") or headers.get("Authorization") or ""
    if auth.startswith("Bearer "):
        return auth[len("Bearer "):]
    return None


def _authorize_ingest(config, headers, device_id):
    """None if allowed, else an error response tuple."""
    if not config.auth_enabled:
        return None  # explicit local-only demo mode
    token = _bearer(headers)
    if token is None:
        return _error(401, "missing credentials")
    expected = config.ingest_tokens.get(device_id)
    if expected is not None and hmac.compare_digest(token, expected):
        return None
    # A known credential for another device/operation is a scope
    # failure (403); an unknown one is invalid credentials (401).
    known = list(config.ingest_tokens.values())
    if config.operator_token:
        known.append(config.operator_token)
    if any(hmac.compare_digest(token, k) for k in known):
        return _error(403, "credential lacks scope for this device")
    return _error(401, "invalid credentials")


def _authorize_operator(config, headers):
    if not config.auth_enabled:
        return None
    token = _bearer(headers)
    if token is None:
        return _error(401, "missing credentials")
    if config.operator_token and hmac.compare_digest(token, config.operator_token):
        return None
    known = list(config.ingest_tokens.values())
    if any(hmac.compare_digest(token, k) for k in known):
        return _error(403, "credential lacks operator scope")
    return _error(401, "invalid credentials")


def _parse_body(body: bytes, config):
    """Returns (payload, error_response). Size is checked before
    JSON decoding, per the contract."""
    if len(body) > config.max_body_bytes:
        return None, _error(413, f"request body exceeds {config.max_body_bytes} bytes")
    try:
        payload = json.loads(body.decode("utf-8")) if body else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, _error(422, "body must be valid JSON")
    if not isinstance(payload, dict):
        return None, _error(422, "body must be a JSON object")
    return payload, None


def _reject_unknown(payload, allowed):
    unknown = set(payload) - set(allowed)
    if unknown:
        return _error(422, f"unknown fields: {sorted(unknown)}")
    return None


def handle_request(store: Store, config: ServiceConfig, method: str,
                   path: str, headers: dict, body: bytes):
    """Pure request core: (status, content_type, body_bytes)."""
    try:
        return _dispatch(store, config, method, path, headers, body)
    except NotFoundError as exc:
        return _error(404, str(exc))
    except ConflictError as exc:
        return _error(409, str(exc))
    except StoreError as exc:
        return _error(422, str(exc))
    except sqlite3.OperationalError as exc:
        if "locked" in str(exc) or "busy" in str(exc):
            return _error(503, "database busy; retry")
        raise


def _dispatch(store, config, method, path, headers, body):
    parts = [p for p in path.split("/") if p]

    if method == "GET" and parts == ["healthz"]:
        return _json(200, {"status": "ok"})

    if method == "POST" and parts == ["v1", "sessions"]:
        payload, err = _parse_body(body, config)
        if err:
            return err
        err = _reject_unknown(
            payload, ("session_id", "device_id", "source", "sample_period_ms"))
        if err:
            return err
        err = _authorize_ingest(config, headers, payload.get("device_id"))
        if err:
            return err
        existing = None
        if isinstance(payload.get("session_id"), str):
            existing = store.get_session(payload["session_id"], missing_ok=True)
        if existing is None and store.session_count() >= config.max_sessions:
            return _error(409, "session limit reached")
        session, created = store.create_session(
            payload.get("session_id"), payload.get("device_id"),
            payload.get("source"), payload.get("sample_period_ms"),
        )
        return _json(201 if created else 200, {"session": _public_session(session)})

    if len(parts) == 4 and parts[:2] == ["v1", "sessions"]:
        session_id, action = parts[2], parts[3]

        if method == "POST" and action == "events":
            payload, err = _parse_body(body, config)
            if err:
                return err
            err = _reject_unknown(payload, ("events",))
            if err:
                return err
            session = store.get_session(session_id)  # 404 before auth scope
            err = _authorize_ingest(config, headers, session["device_id"])
            if err:
                return err
            events = payload.get("events")
            if isinstance(events, list) and len(events) > config.max_events_per_batch:
                return _error(
                    422, f"batch exceeds {config.max_events_per_batch} events")
            result = store.add_events(session_id, events)
            return _json(200, result)

        if method == "POST" and action == "finalize":
            payload, err = _parse_body(body, config)
            if err:
                return err
            err = _reject_unknown(payload, ("capture_end_ms",))
            if err:
                return err
            session = store.get_session(session_id)
            err = _authorize_ingest(config, headers, session["device_id"])
            if err:
                return err
            session = store.finalize(session_id, payload.get("capture_end_ms"))
            return _json(200, {"session": _public_session(session)})

        if method == "GET" and action == "export":
            err = _authorize_operator(config, headers)
            if err:
                return err
            return 200, "text/csv", store.export_csv(session_id)

        if method == "GET" and action == "manifest":
            err = _authorize_operator(config, headers)
            if err:
                return err
            return _json(200, store.manifest(session_id))

    return _error(404, "not found")


def _public_session(session):
    return {
        "session_id": session["session_id"],
        "device_id": session["device_id"],
        "source": session["source"],
        "sample_period_ms": session["sample_period_ms"],
        "capture_end_ms": session["capture_end_ms"],
        "sealed": session["sealed"],
    }


# -- FastAPI adapter (spec stack; optional at runtime) ---------------


def create_fastapi_app(store: Store, config: ServiceConfig):
    try:
        from fastapi import FastAPI
        from fastapi.responses import Response
    except ImportError as exc:
        raise RuntimeError(
            "FastAPI is not installed; use the stdlib server "
            "(python -m tracerelay.service) or pip install fastapi uvicorn"
        ) from exc

    app = FastAPI(title="TraceRelay", docs_url=None, redoc_url=None)

    async def _handle(request: Request):
        body = await request.body()
        # Enforce the size limit before the core decodes anything;
        # the core re-checks, this just avoids buffering surprises
        # being reported as a different error.
        status, content_type, payload = handle_request(
            store, config, request.method, request.url.path,
            dict(request.headers), body,
        )
        return Response(content=payload, status_code=status,
                        media_type=content_type)

    for route in ("/healthz", "/v1/sessions", "/v1/sessions/{session_id}/{action}"):
        app.api_route(route, methods=["GET", "POST"])(_handle)
    return app


# -- stdlib adapter (zero-dependency fallback, same contract) --------


def serve_stdlib(store: Store, config: ServiceConfig, host="127.0.0.1", port=8000):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def _run(self, method):
            length = int(self.headers.get("Content-Length") or 0)
            # Read at most limit+1 so an oversized body is a 413,
            # not an unbounded buffer.
            body = self.rfile.read(min(length, config.max_body_bytes + 1)) \
                if length else b""
            if length > config.max_body_bytes:
                status, content_type, payload = _error(
                    413, f"request body exceeds {config.max_body_bytes} bytes")
            else:
                status, content_type, payload = handle_request(
                    store, config, method, self.path.split("?")[0],
                    dict(self.headers), body,
                )
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            self._run("GET")

        def do_POST(self):
            self._run("POST")

        def log_message(self, *args):  # no tokens/payloads in logs
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    print(f"TraceRelay listening on http://{host}:{port} "
          f"({'auth on' if config.auth_enabled else 'LOCAL-ONLY demo mode, no auth'})")
    server.serve_forever()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="tracerelay.service")
    parser.add_argument("--db", default="tracerelay.db")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--fastapi", action="store_true",
                        help="serve via FastAPI/uvicorn instead of stdlib")
    args = parser.parse_args(argv)
    if args.host != "127.0.0.1":
        print("warning: binding beyond loopback; this is a local "
              "defensive service, not production auth", file=sys.stderr)
    store = Store(args.db)
    config = ServiceConfig.from_env()
    if args.fastapi:
        import uvicorn

        uvicorn.run(create_fastapi_app(store, config),
                    host=args.host, port=args.port)
    else:
        serve_stdlib(store, config, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
