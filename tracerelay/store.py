"""SQLite durable event log for TraceRelay (Day 4).

One writer, local file. Sessions are created once, events are
appended in bounded batches, and a session is sealed with an
explicit capture end before it can be exported. Ingest is
idempotent: an exact retry of an already-stored (session_id, seq)
row is a duplicate, not a second row; the same seq with different
contents is a conflict and rejects the whole batch. That is what
makes a client retry after a lost acknowledgement safe.

This module stores and exports; it never detects incidents.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from .contracts import HEADER, ID_RE, MAX_INT, missing_seqs

EVENT_FIELDS = ("seq", "device_elapsed_ms", "observed_ms", "value")


class StoreError(ValueError):
    """Invalid contract input (maps to HTTP 422)."""


class NotFoundError(StoreError):
    """Missing session (maps to HTTP 404)."""


class ConflictError(StoreError):
    """Conflicting state or payload (maps to HTTP 409)."""


def _check_id(name, value):
    if not isinstance(value, str) or not ID_RE.match(value):
        raise StoreError(f"{name} must match [A-Za-z0-9_-]{{1,64}}, got {value!r}")
    return value


def _check_int(name, value, lo, hi):
    if isinstance(value, bool) or not isinstance(value, int):
        raise StoreError(f"{name} must be an integer, got {value!r}")
    if not lo <= value <= hi:
        raise StoreError(f"{name}={value} out of range [{lo}, {hi}]")
    return value


def validate_event(raw) -> dict:
    """Validate one event object; returns a clean dict of the 4 fields."""
    if not isinstance(raw, dict):
        raise StoreError(f"event must be an object, got {raw!r}")
    unknown = set(raw) - set(EVENT_FIELDS)
    if unknown:
        raise StoreError(f"event has unknown fields: {sorted(unknown)}")
    event = {}
    for field in EVENT_FIELDS:
        if field not in raw:
            raise StoreError(f"event missing field: {field}")
        hi = 1023 if field == "value" else MAX_INT
        event[field] = _check_int(field, raw[field], 0, hi)
    return event


_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    device_id TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('synthetic', 'arduino')),
    sample_period_ms INTEGER NOT NULL CHECK (sample_period_ms >= 1),
    capture_end_ms INTEGER
);
CREATE TABLE IF NOT EXISTS events (
    ingest_id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(session_id),
    seq INTEGER NOT NULL,
    device_elapsed_ms INTEGER NOT NULL,
    observed_ms INTEGER NOT NULL,
    value INTEGER NOT NULL,
    UNIQUE (session_id, seq)
);
CREATE INDEX IF NOT EXISTS events_session_observed
    ON events (session_id, observed_ms, ingest_id);
"""


class Store:
    """SQLite-backed session/event store. One instance per DB file."""

    def __init__(self, path):
        self.path = str(path)
        # check_same_thread=False: the HTTP layer serves from worker
        # threads; a lock-free single connection plus SQLite's own
        # locking keeps one writer at a time for this local service.
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA journal_mode = WAL")
        # NORMAL is the documented local-demo durability choice:
        # commits survive process exit; only an OS crash can lose
        # the last transactions. Receipt is not claimed as more.
        self._conn.execute("PRAGMA synchronous = NORMAL")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self):
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- sessions ---------------------------------------------------

    def create_session(self, session_id, device_id, source, sample_period_ms):
        """Create a session. Identical repeat returns (session, False);
        conflicting reuse of the id raises ConflictError."""
        session_id = _check_id("session_id", session_id)
        device_id = _check_id("device_id", device_id)
        if source not in ("synthetic", "arduino"):
            raise StoreError(f"source must be synthetic or arduino, got {source!r}")
        sample_period_ms = _check_int("sample_period_ms", sample_period_ms, 1, MAX_INT)
        existing = self.get_session(session_id, missing_ok=True)
        if existing is not None:
            same = (
                existing["device_id"] == device_id
                and existing["source"] == source
                and existing["sample_period_ms"] == sample_period_ms
            )
            if not same:
                raise ConflictError(
                    f"session {session_id!r} already exists with different metadata"
                )
            return existing, False
        with self._conn:
            self._conn.execute(
                "INSERT INTO sessions VALUES (?, ?, ?, ?, NULL)",
                (session_id, device_id, source, sample_period_ms),
            )
        return self.get_session(session_id), True

    def get_session(self, session_id, missing_ok=False):
        row = self._conn.execute(
            "SELECT * FROM sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
        if row is None:
            if missing_ok:
                return None
            raise NotFoundError(f"session not found: {session_id!r}")
        session = dict(row)
        session["sealed"] = session["capture_end_ms"] is not None
        return session

    def session_count(self) -> int:
        return self._conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]

    # -- events -----------------------------------------------------

    def add_events(self, session_id, raw_events):
        """Validate then write one batch in a single transaction.

        Returns {"inserted": n, "duplicates": m} after commit.
        Exact duplicates (same seq, same contents) are idempotent
        retries. Any conflicting seq, invalid event, or write after
        sealing rejects the entire batch with nothing written.
        """
        session = self.get_session(session_id)
        if session["sealed"]:
            raise ConflictError(f"session {session_id!r} is sealed; no writes after sealing")
        if not isinstance(raw_events, list):
            raise StoreError("events must be a list")
        events = [validate_event(raw) for raw in raw_events]

        # Conflicting repeats inside one batch reject everything.
        by_seq = {}
        for event in events:
            prior = by_seq.setdefault(event["seq"], event)
            if prior != event:
                raise ConflictError(
                    f"seq {event['seq']} appears twice in batch with different contents"
                )

        # Only the batch's seqs are needed for duplicate/conflict
        # checks; loading the whole session per batch made ingest
        # O(session) per batch (found by the Day 8 benchmark).
        seqs = list(by_seq)
        placeholders = ",".join("?" * len(seqs))
        existing = {
            row["seq"]: dict(row)
            for row in self._conn.execute(
                "SELECT seq, device_elapsed_ms, observed_ms, value "
                f"FROM events WHERE session_id = ? AND seq IN ({placeholders})",
                (session_id, *seqs),
            )
        } if seqs else {}
        max_observed = self._conn.execute(
            "SELECT MAX(observed_ms) FROM events WHERE session_id = ?",
            (session_id,),
        ).fetchone()[0]

        inserted = duplicates = 0
        prev_new_observed = max_observed
        to_insert = []
        seen_in_batch = set()
        for event in events:
            seq = event["seq"]
            if seq in seen_in_batch:
                duplicates += 1  # exact repeat within the batch
                continue
            seen_in_batch.add(seq)
            stored = existing.get(seq)
            if stored is not None:
                if all(stored[f] == event[f] for f in EVENT_FIELDS):
                    duplicates += 1  # idempotent retry
                    continue
                raise ConflictError(
                    f"seq {seq} already stored with different contents"
                )
            # New rows must not move the collector clock backwards:
            # replay iterates recorded arrival order. A late seq may
            # fill a sequence gap, but its observed_ms is arrival
            # time, so it cannot predate what was already seen.
            if prev_new_observed is not None and event["observed_ms"] < prev_new_observed:
                raise StoreError(
                    f"observed_ms {event['observed_ms']} goes backwards "
                    f"(previous {prev_new_observed})"
                )
            prev_new_observed = event["observed_ms"]
            to_insert.append(event)
            inserted += 1

        with self._conn:  # one transaction: all rows or none
            self._conn.executemany(
                "INSERT INTO events (session_id, seq, device_elapsed_ms, "
                "observed_ms, value) VALUES (?, ?, ?, ?, ?)",
                [
                    (session_id, e["seq"], e["device_elapsed_ms"],
                     e["observed_ms"], e["value"])
                    for e in to_insert
                ],
            )
        return {"inserted": inserted, "duplicates": duplicates}

    def finalize(self, session_id, capture_end_ms):
        """Seal a session. Identical repeat is harmless; a different
        end on a sealed session is a conflict."""
        session = self.get_session(session_id)
        capture_end_ms = _check_int("capture_end_ms", capture_end_ms, 0, MAX_INT)
        if session["sealed"]:
            if session["capture_end_ms"] == capture_end_ms:
                return session
            raise ConflictError(
                f"session {session_id!r} already sealed with "
                f"capture_end_ms {session['capture_end_ms']}"
            )
        row = self._conn.execute(
            "SELECT MAX(observed_ms) FROM events WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        max_observed = row[0]
        if max_observed is not None and capture_end_ms < max_observed:
            raise StoreError(
                f"capture_end_ms {capture_end_ms} is before last "
                f"observed_ms {max_observed}"
            )
        with self._conn:
            self._conn.execute(
                "UPDATE sessions SET capture_end_ms = ? WHERE session_id = ?",
                (capture_end_ms, session_id),
            )
        return self.get_session(session_id)

    # -- export -----------------------------------------------------

    def _rows(self, session_id):
        return self._conn.execute(
            "SELECT seq, device_elapsed_ms, observed_ms, value FROM events "
            "WHERE session_id = ? ORDER BY observed_ms, ingest_id",
            (session_id,),
        ).fetchall()

    def export_csv(self, session_id) -> bytes:
        """Canonical sealed CSV: UTF-8, LF, stable row order."""
        session = self.get_session(session_id)
        if not session["sealed"]:
            raise ConflictError(f"session {session_id!r} is not sealed; export refused")
        lines = [",".join(HEADER)]
        for row in self._rows(session_id):
            lines.append(
                f"{session['session_id']},{session['device_id']},{row['seq']},"
                f"{row['device_elapsed_ms']},{row['observed_ms']},{row['value']}"
            )
        return ("\n".join(lines) + "\n").encode("utf-8")

    def manifest(self, session_id) -> dict:
        session = self.get_session(session_id)
        raw = self.export_csv(session_id)  # raises unless sealed
        rows = self._rows(session_id)
        seqs = [r["seq"] for r in rows]
        # Capped enumeration, exact count: seq span can be ~2^31.
        missing, missing_count = missing_seqs(seqs)
        return {
            "schema_version": 1,
            "session_id": session["session_id"],
            "device_id": session["device_id"],
            "source": session["source"],
            "sample_period_ms": session["sample_period_ms"],
            "capture_end_ms": session["capture_end_ms"],
            "events_sha256": hashlib.sha256(raw).hexdigest(),
            "event_count": len(rows),
            "seq_missing_within_bounds": missing,
            "seq_missing_count": missing_count,
            "capture_span_ms": (
                max(r["observed_ms"] for r in rows) - min(r["observed_ms"] for r in rows)
                if rows else 0
            ),
        }


def main(argv=None) -> int:
    """Local export CLI: python -m tracerelay.store <db> <session> <out-dir>"""
    import sys

    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 3:
        print("usage: python -m tracerelay.store <db> <session-id> <out-dir>",
              file=sys.stderr)
        return 2
    db, session_id, out_dir = argv
    try:
        with Store(db) as store:
            raw = store.export_csv(session_id)
            manifest = store.manifest(session_id)
    except StoreError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "events.csv").write_bytes(raw)
    (out / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    print(f"exported {manifest['event_count']} events to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
