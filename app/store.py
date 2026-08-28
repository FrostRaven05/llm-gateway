from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from app.models import RunEvent


class SQLiteStore:
    def __init__(self, path: str | Path = "gateway.db") -> None:
        self.path = str(path)
        self._connection = sqlite3.connect(self.path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS traces (
                trace_id TEXT PRIMARY KEY,
                created_at REAL NOT NULL,
                payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS runs (
                run_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                cancelled INTEGER NOT NULL DEFAULT 0,
                checkpoint TEXT NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS events (
                run_id TEXT NOT NULL,
                seq INTEGER NOT NULL,
                type TEXT NOT NULL,
                data TEXT NOT NULL,
                created_at REAL NOT NULL,
                PRIMARY KEY (run_id, seq)
            );
            """
        )
        self._connection.commit()

    def record_trace(self, trace_id: str, payload: dict[str, Any]) -> None:
        with self._lock:
            self._connection.execute(
                "INSERT OR REPLACE INTO traces(trace_id, created_at, payload) VALUES (?, ?, ?)",
                (trace_id, time.time(), json.dumps(payload, ensure_ascii=False)),
            )
            self._connection.commit()

    def get_trace(self, trace_id: str) -> dict[str, Any] | None:
        row = self._connection.execute(
            "SELECT payload FROM traces WHERE trace_id = ?", (trace_id,)
        ).fetchone()
        return json.loads(row["payload"]) if row else None

    def create_run(self, run_id: str) -> None:
        with self._lock:
            self._connection.execute(
                "INSERT INTO runs(run_id, status, checkpoint, updated_at) VALUES (?, 'running', '{}', ?)",
                (run_id, time.time()),
            )
            self._connection.commit()

    def update_run(self, run_id: str, *, status: str, checkpoint: dict[str, Any]) -> None:
        with self._lock:
            self._connection.execute(
                "UPDATE runs SET status=?, checkpoint=?, updated_at=? WHERE run_id=?",
                (status, json.dumps(checkpoint, ensure_ascii=False), time.time(), run_id),
            )
            self._connection.commit()

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        row = self._connection.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if not row:
            return None
        return {
            "run_id": row["run_id"],
            "status": row["status"],
            "cancelled": bool(row["cancelled"]),
            "checkpoint": json.loads(row["checkpoint"]),
            "updated_at": row["updated_at"],
        }

    def append_event(self, run_id: str, event_type: str, data: dict[str, Any] | None = None) -> RunEvent:
        with self._lock:
            row = self._connection.execute(
                "SELECT COALESCE(MAX(seq), -1) + 1 AS seq FROM events WHERE run_id=?", (run_id,)
            ).fetchone()
            event = RunEvent(run_id=run_id, seq=row["seq"], type=event_type, data=data or {})
            self._connection.execute(
                "INSERT INTO events(run_id, seq, type, data, created_at) VALUES (?, ?, ?, ?, ?)",
                (event.run_id, event.seq, event.type, json.dumps(event.data, ensure_ascii=False), event.created_at),
            )
            self._connection.commit()
        return event

    def list_events(self, run_id: str, after_seq: int = -1) -> list[RunEvent]:
        rows = self._connection.execute(
            "SELECT * FROM events WHERE run_id=? AND seq>? ORDER BY seq", (run_id, after_seq)
        ).fetchall()
        return [
            RunEvent(
                run_id=row["run_id"],
                seq=row["seq"],
                type=row["type"],
                data=json.loads(row["data"]),
                created_at=row["created_at"],
            )
            for row in rows
        ]

    def cancel_run(self, run_id: str) -> bool:
        with self._lock:
            cursor = self._connection.execute(
                "UPDATE runs SET cancelled=1, updated_at=? WHERE run_id=?", (time.time(), run_id)
            )
            self._connection.commit()
        return cursor.rowcount > 0

    def is_cancelled(self, run_id: str) -> bool:
        row = self._connection.execute("SELECT cancelled FROM runs WHERE run_id=?", (run_id,)).fetchone()
        return bool(row and row["cancelled"])

