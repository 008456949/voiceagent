"""Durable state: the internal do-not-call list and the append-only call log.

SQLite from the standard library, so it runs anywhere with no setup. The call
log is a stream of events per call (gate decision, disclosures, transcript
lines, outcome); nothing is updated in place. A call's current record is the
fold of its events.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS dnc (
    number      TEXT PRIMARY KEY,      -- E.164
    scope       TEXT NOT NULL DEFAULT 'number',
    added_at    TEXT NOT NULL,
    call_id     TEXT,
    snippet     TEXT
);
CREATE TABLE IF NOT EXISTS call_events (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    call_id     TEXT NOT NULL,
    at          TEXT NOT NULL,         -- UTC ISO 8601
    kind        TEXT NOT NULL,
    data        TEXT NOT NULL          -- JSON
);
CREATE INDEX IF NOT EXISTS call_events_call ON call_events(call_id, seq);
CREATE TRIGGER IF NOT EXISTS call_events_no_update BEFORE UPDATE ON call_events
BEGIN SELECT RAISE(ABORT, 'call log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS call_events_no_delete BEFORE DELETE ON call_events
WHEN (SELECT value FROM settings WHERE key = 'allow_delete') IS NOT 'yes'
BEGIN SELECT RAISE(ABORT, 'call log is append-only'); END;
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
"""


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_call_id() -> str:
    return "call_" + uuid.uuid4().hex[:16]


class Store:
    def __init__(self, path: str | Path = ":memory:"):
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        # settings must exist before the trigger that reads it fires
        self._db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
        self._db.executescript(SCHEMA)
        self._db.commit()

    # ---- do-not-call ------------------------------------------------------
    def is_dnc(self, e164: str) -> bool:
        with self._lock:
            row = self._db.execute("SELECT 1 FROM dnc WHERE number = ?", (e164,)).fetchone()
        return row is not None

    def add_dnc(self, e164: str, call_id: str | None = None, snippet: str = "") -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR IGNORE INTO dnc(number, added_at, call_id, snippet) VALUES (?,?,?,?)",
                (e164, utcnow().isoformat(), call_id, snippet[:500]),
            )
            self._db.commit()

    def remove_dnc(self, e164: str) -> None:
        """Owner-only. Not exposed to agents."""
        with self._lock:
            self._db.execute("DELETE FROM dnc WHERE number = ?", (e164,))
            self._db.commit()

    # ---- call log ---------------------------------------------------------
    def log(self, call_id: str, kind: str, **data: Any) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO call_events(call_id, at, kind, data) VALUES (?,?,?,?)",
                (call_id, utcnow().isoformat(), kind, json.dumps(data, default=str)),
            )
            self._db.commit()

    def events(self, call_id: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT at, kind, data FROM call_events WHERE call_id = ? ORDER BY seq", (call_id,)
            ).fetchall()
        return [{"at": r["at"], "kind": r["kind"], **json.loads(r["data"])} for r in rows]

    def dials_since(self, since: datetime, e164: str | None = None) -> int:
        """Count dial attempts the gate allowed since `since` (for rate limits)."""
        q = "SELECT data FROM call_events WHERE kind = 'gate' AND at >= ?"
        with self._lock:
            rows = self._db.execute(q, (since.isoformat(),)).fetchall()
        n = 0
        for r in rows:
            d = json.loads(r["data"])
            if d.get("decision") != "allow":
                continue
            if e164 is None or d.get("e164") == e164:
                n += 1
        return n

    def call_record(self, call_id: str) -> dict:
        """Fold events into the record shape from the safety spec."""
        ev = self.events(call_id)
        rec: dict[str, Any] = {
            "call_id": call_id,
            "disclosures": [],
            "transcript": [],
            "steering": [],
            "outcome": None,
        }
        for e in ev:
            k = e["kind"]
            if k == "request":
                rec.update({x: e.get(x) for x in ("to", "purpose", "consent_basis", "direction")})
            elif k == "gate":
                rec["gate"] = {x: e.get(x) for x in ("decision", "checks", "policy_version", "e164", "time_zones")}
            elif k == "dialed":
                rec["provider_call_id"] = e.get("provider_call_id")
                rec["caller_id"] = e.get("caller_id")
                rec["start"] = e["at"]
            elif k == "disclosure":
                rec["disclosures"].append({"type": e.get("type"), "at": e["at"]})
            elif k == "transcript":
                rec["transcript"].append({"role": e.get("role"), "text": e.get("text"), "at": e["at"]})
            elif k == "outcome":
                rec["outcome"] = e.get("outcome")
                rec["end"] = e["at"]
            elif k == "blocked_output":
                rec.setdefault("blocked_output", []).append(e.get("reason"))
        types = {d["type"] for d in rec["disclosures"]}
        if rec.get("start") and rec["outcome"] in ("completed", "dnc_requested"):
            rec["missing_disclosures"] = sorted({"opening", "closing"} - types)
        return rec
