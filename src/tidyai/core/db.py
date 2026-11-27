"""SQLite persistence: scan history, audit log, actions and AI telemetry.

The database is deliberately boring: plain ``sqlite3`` with explicit SQL,
short-lived connections and WAL journaling.  Every mutation of the user's PC
must produce an audit row *and* (where reversible) an action row with an undo
payload.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from loguru import logger

from tidyai.core import paths
from tidyai.core.decisions import KeptPaths, path_key

SCHEMA_VERSION = 2

_SCHEMA = """
CREATE TABLE IF NOT EXISTS scans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    kind TEXT NOT NULL DEFAULT 'scan',
    status TEXT NOT NULL DEFAULT 'running',
    total_size_bytes INTEGER NOT NULL DEFAULT 0,
    item_count INTEGER NOT NULL DEFAULT 0,
    freed_bytes INTEGER NOT NULL DEFAULT 0,
    summary_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS scan_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scan_id INTEGER NOT NULL REFERENCES scans(id) ON DELETE CASCADE,
    candidate_id TEXT NOT NULL,
    category TEXT NOT NULL,
    path TEXT NOT NULL,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    file_count INTEGER NOT NULL DEFAULT 0,
    risk TEXT NOT NULL DEFAULT 'safe',
    ai_verdict TEXT,
    reason TEXT NOT NULL DEFAULT '',
    selected INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_scan_items_scan ON scan_items(scan_id);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    event_type TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL,
    result TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT 'user',
    session_id TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts DESC);

CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    target TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    undo_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'applied',
    undoable INTEGER NOT NULL DEFAULT 0,
    undone_at TEXT
);

CREATE TABLE IF NOT EXISTS ai_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    ok INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS metrics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    label TEXT NOT NULL,
    data_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    path TEXT NOT NULL,
    meta_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS decisions (
    path_key TEXT PRIMARY KEY,
    path TEXT NOT NULL,
    verdict TEXT NOT NULL CHECK (verdict IN ('safe', 'review', 'keep')),
    rule_risk TEXT,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    ts TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scan_items_path ON scan_items(path);
"""


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True)
class AuditEntry:
    ts: str
    event_type: str
    action: str
    target: str
    result: str
    detail: str = ""
    actor: str = "user"
    session_id: str = ""
    id: int = 0


@dataclass(frozen=True)
class ActionRecord:
    id: int
    ts: str
    kind: str
    target: str
    payload: dict[str, Any]
    undo: dict[str, Any]
    status: str
    undoable: bool
    undone_at: str | None


@dataclass(frozen=True)
class ScanRecord:
    id: int
    started_at: str
    finished_at: str | None
    kind: str
    status: str
    total_size_bytes: int
    item_count: int
    freed_bytes: int
    summary: dict[str, Any]


@dataclass(frozen=True)
class Decision:
    path: str
    verdict: str
    rule_risk: str | None
    size_bytes: int
    ts: str


class Database:
    """Small repository around a single SQLite file."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or paths.database_file()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    # ------------------------------------------------------------------
    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=15.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def initialize(self) -> None:
        with self.connect() as connection:
            connection.executescript(_SCHEMA)
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version < SCHEMA_VERSION:
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        logger.debug("Database ready at {}", self.path)

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        with self.connect() as connection:
            cursor = connection.execute(sql, params)
            return int(cursor.lastrowid or 0)

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        with self.connect() as connection:
            return list(connection.execute(sql, params).fetchall())

    # -- scans ----------------------------------------------------------
    def start_scan(self, kind: str = "scan") -> int:
        return self.execute(
            "INSERT INTO scans (started_at, kind, status) VALUES (?, ?, 'running')",
            (utc_now(), kind),
        )

    def finish_scan(
        self,
        scan_id: int,
        *,
        status: str,
        total_size_bytes: int,
        item_count: int,
        summary: dict[str, Any] | None = None,
        freed_bytes: int = 0,
    ) -> None:
        self.execute(
            "UPDATE scans SET finished_at = ?, status = ?, total_size_bytes = ?, "
            "item_count = ?, freed_bytes = ?, summary_json = ? WHERE id = ?",
            (
                utc_now(),
                status,
                total_size_bytes,
                item_count,
                freed_bytes,
                json.dumps(summary or {}, ensure_ascii=False),
                scan_id,
            ),
        )

    def add_scan_items(self, scan_id: int, items: Sequence[dict[str, Any]]) -> None:
        with self.connect() as connection:
            connection.executemany(
                "INSERT INTO scan_items (scan_id, candidate_id, category, path, "
                "size_bytes, file_count, risk, ai_verdict, reason, selected) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        scan_id,
                        item.get("id", ""),
                        item.get("category", ""),
                        item.get("path", ""),
                        int(item.get("size_bytes", 0)),
                        int(item.get("file_count", 0)),
                        item.get("risk", "safe"),
                        item.get("ai_verdict"),
                        item.get("reason", ""),
                        int(bool(item.get("selected", False))),
                    )
                    for item in items
                ],
            )

    def list_scans(self, limit: int = 100) -> list[ScanRecord]:
        rows = self.query("SELECT * FROM scans ORDER BY id DESC LIMIT ?", (limit,))
        return [
            ScanRecord(
                id=int(row["id"]),
                started_at=row["started_at"],
                finished_at=row["finished_at"],
                kind=row["kind"],
                status=row["status"],
                total_size_bytes=int(row["total_size_bytes"]),
                item_count=int(row["item_count"]),
                freed_bytes=int(row["freed_bytes"]),
                summary=json.loads(row["summary_json"] or "{}"),
            )
            for row in rows
        ]

    def get_scan(self, scan_id: int) -> ScanRecord | None:
        rows = self.query("SELECT * FROM scans WHERE id = ?", (scan_id,))
        if not rows:
            return None
        row = rows[0]
        return ScanRecord(
            id=int(row["id"]),
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            kind=row["kind"],
            status=row["status"],
            total_size_bytes=int(row["total_size_bytes"]),
            item_count=int(row["item_count"]),
            freed_bytes=int(row["freed_bytes"]),
            summary=json.loads(row["summary_json"] or "{}"),
        )

    def update_item_verdicts(
        self, scan_id: int, verdicts: Mapping[str, tuple[str | None, str, str]]
    ) -> None:
        """Store ``candidate_id -> (ai_verdict, final_risk, reason)``."""
        with self.connect() as connection:
            connection.executemany(
                "UPDATE scan_items SET ai_verdict = ?, risk = ?, reason = ? "
                "WHERE scan_id = ? AND candidate_id = ?",
                [
                    (ai, final, reason, scan_id, candidate)
                    for candidate, (ai, final, reason) in verdicts.items()
                ],
            )

    def list_scan_items(self, scan_id: int, limit: int = 500) -> list[dict[str, Any]]:
        rows = self.query(
            "SELECT * FROM scan_items WHERE scan_id = ? ORDER BY size_bytes DESC LIMIT ?",
            (scan_id, limit),
        )
        return [dict(row) for row in rows]

    def training_items(self, limit: int) -> list[dict[str, Any]]:
        """The latest record of every path ever found, newest first."""
        rows = self.query(
            "SELECT path, size_bytes, risk FROM scan_items WHERE id IN "
            "(SELECT max(id) FROM scan_items GROUP BY path) ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        return [dict(row) for row in rows]

    # -- the user's decisions ---------------------------------------------
    def set_decision(
        self, path: str, verdict: str, *, size_bytes: int = 0, rule_risk: str | None = None
    ) -> None:
        """Remember (or replace) what the user said about one path."""
        self.execute(
            "INSERT INTO decisions (path_key, path, verdict, rule_risk, size_bytes, ts) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(path_key) DO UPDATE SET "
            "verdict = excluded.verdict, rule_risk = excluded.rule_risk, "
            "size_bytes = excluded.size_bytes, ts = excluded.ts",
            (path_key(path), path, verdict, rule_risk, size_bytes, utc_now()),
        )

    def remove_decision(self, path: str) -> None:
        self.execute("DELETE FROM decisions WHERE path_key = ?", (path_key(path),))

    def list_decisions(self) -> list[Decision]:
        rows = self.query(
            "SELECT path, verdict, rule_risk, size_bytes, ts FROM decisions ORDER BY ts DESC"
        )
        return [Decision(**dict(row)) for row in rows]

    def kept_paths(self) -> KeptPaths:
        rows = self.query("SELECT path FROM decisions WHERE verdict = 'keep'")
        return KeptPaths(row["path"] for row in rows)

    # -- metrics --------------------------------------------------------
    def add_metrics(self, label: str, data: Mapping[str, Any]) -> int:
        return self.execute(
            "INSERT INTO metrics (ts, label, data_json) VALUES (?, ?, ?)",
            (utc_now(), label, json.dumps(dict(data))),
        )

    def first_metrics(self, label: str) -> dict[str, Any] | None:
        rows = self.query(
            "SELECT ts, data_json FROM metrics WHERE label = ? ORDER BY id LIMIT 1", (label,)
        )
        if not rows:
            return None
        return {"ts": rows[0]["ts"], **json.loads(rows[0]["data_json"])}

    # -- audit ----------------------------------------------------------
    def add_audit(
        self,
        event_type: str,
        action: str,
        target: str,
        result: str,
        *,
        detail: str = "",
        actor: str = "user",
        session_id: str = "",
    ) -> int:
        return self.execute(
            "INSERT INTO audit_log (ts, event_type, action, target, result, detail, "
            "actor, session_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (utc_now(), event_type, action, target, result, detail, actor, session_id),
        )

    def list_audit(self, limit: int = 500) -> list[AuditEntry]:
        rows = self.query("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,))
        return [
            AuditEntry(
                id=int(row["id"]),
                ts=row["ts"],
                event_type=row["event_type"],
                action=row["action"],
                target=row["target"],
                result=row["result"],
                detail=row["detail"],
                actor=row["actor"],
                session_id=row["session_id"],
            )
            for row in rows
        ]

    # -- actions / undo -------------------------------------------------
    def add_action(
        self,
        kind: str,
        target: str,
        *,
        payload: dict[str, Any] | None = None,
        undo: dict[str, Any] | None = None,
        status: str = "applied",
        undoable: bool = True,
    ) -> int:
        return self.execute(
            "INSERT INTO actions (ts, kind, target, payload_json, undo_json, status, "
            "undoable) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                utc_now(),
                kind,
                target,
                json.dumps(payload or {}, ensure_ascii=False),
                json.dumps(undo or {}, ensure_ascii=False),
                status,
                int(undoable),
            ),
        )

    def list_actions(self, limit: int = 200) -> list[ActionRecord]:
        rows = self.query("SELECT * FROM actions ORDER BY id DESC LIMIT ?", (limit,))
        result: list[ActionRecord] = []
        for row in rows:
            result.append(
                ActionRecord(
                    id=int(row["id"]),
                    ts=row["ts"],
                    kind=row["kind"],
                    target=row["target"],
                    payload=json.loads(row["payload_json"] or "{}"),
                    undo=json.loads(row["undo_json"] or "{}"),
                    status=row["status"],
                    undoable=bool(row["undoable"]),
                    undone_at=row["undone_at"],
                )
            )
        return result

    def mark_action_undone(self, action_id: int) -> None:
        self.execute(
            "UPDATE actions SET status = 'undone', undone_at = ? WHERE id = ?",
            (utc_now(), action_id),
        )

    def mark_action_status(self, action_id: int, status: str) -> None:
        self.execute("UPDATE actions SET status = ? WHERE id = ?", (status, action_id))

    def add_freed_bytes(self, scan_id: int, amount: int) -> None:
        if scan_id <= 0 or amount <= 0:
            return
        self.execute(
            "UPDATE scans SET freed_bytes = freed_bytes + ? WHERE id = ?",
            (int(amount), scan_id),
        )

    # -- AI telemetry ---------------------------------------------------
    def add_ai_request(
        self,
        *,
        provider: str,
        model: str,
        request_hash: str,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        latency_ms: int = 0,
        ok: bool = True,
        error: str = "",
    ) -> int:
        return self.execute(
            "INSERT INTO ai_requests (ts, provider, model, request_hash, prompt_tokens, "
            "completion_tokens, latency_ms, ok, error) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                utc_now(),
                provider,
                model,
                request_hash,
                prompt_tokens,
                completion_tokens,
                latency_ms,
                int(ok),
                error[:500],
            ),
        )

    # -- reports --------------------------------------------------------
    def add_report(self, kind: str, path: str, meta: dict[str, Any] | None = None) -> int:
        return self.execute(
            "INSERT INTO reports (ts, kind, path, meta_json) VALUES (?, ?, ?, ?)",
            (utc_now(), kind, path, json.dumps(meta or {}, ensure_ascii=False)),
        )
