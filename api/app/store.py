"""Durable SQLite storage for the IVS (issue A1)"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass, field
from threading import Lock
from typing import Any, Optional


@dataclass
class BaselineRecord:
    baseline_id: str
    tenant_id: str
    kind: str
    sha256: str
    algorithm: str
    registered_at: str
    object_meta: dict[str, Any] = field(default_factory=dict)
    context: dict[str, Any] = field(default_factory=dict)


@dataclass
class VerificationRecord:
    verification_id: str
    baseline_id: Optional[str]
    tenant_id: str
    verdict: str
    detail: dict[str, Any]
    checked_at: str
    object_meta: dict[str, Any] = field(default_factory=dict)


class SqliteStore:
    def __init__(self, db_path: str | None = None) -> None:
        self._path = db_path or os.getenv("IVS_DB_PATH", "ivs.db")
        self._lock = Lock()
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._create_tables()

    def _create_tables(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS baselines (
                    baseline_id   TEXT PRIMARY KEY,
                    tenant_id     TEXT NOT NULL,
                    kind          TEXT NOT NULL,
                    sha256        TEXT NOT NULL,
                    algorithm     TEXT NOT NULL,
                    registered_at TEXT NOT NULL,
                    object_meta   TEXT NOT NULL DEFAULT '{}',
                    context       TEXT NOT NULL DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS verifications (
                    verification_id TEXT PRIMARY KEY,
                    baseline_id     TEXT,
                    tenant_id       TEXT NOT NULL,
                    verdict         TEXT NOT NULL,
                    detail          TEXT NOT NULL DEFAULT '{}',
                    checked_at      TEXT NOT NULL,
                    object_meta     TEXT NOT NULL DEFAULT '{}'
                );
                """
            )
            self._conn.commit()

    def put_baseline(self, record: BaselineRecord) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO baselines
                    (baseline_id, tenant_id, kind, sha256, algorithm,
                     registered_at, object_meta, context)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.baseline_id,
                    record.tenant_id,
                    record.kind,
                    record.sha256,
                    record.algorithm,
                    record.registered_at,
                    json.dumps(record.object_meta),
                    json.dumps(record.context),
                ),
            )
            self._conn.commit()

    def get_baseline(self, baseline_id: str) -> Optional[BaselineRecord]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM baselines WHERE baseline_id = ?",
                (baseline_id,),
            ).fetchone()
        return self._row_to_baseline(row) if row else None

    @staticmethod
    def _row_to_baseline(row: sqlite3.Row) -> BaselineRecord:
        return BaselineRecord(
            baseline_id=row["baseline_id"],
            tenant_id=row["tenant_id"],
            kind=row["kind"],
            sha256=row["sha256"],
            algorithm=row["algorithm"],
            registered_at=row["registered_at"],
            object_meta=json.loads(row["object_meta"]),
            context=json.loads(row["context"]),
        )

    def find_baseline(self, tenant_id: str, sha256: str) -> Optional[BaselineRecord]:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM baselines
                WHERE tenant_id = ? AND sha256 = ?
                LIMIT 1
                """,
                (tenant_id, sha256),
            ).fetchone()
        return self._row_to_baseline(row) if row else None

    def put_verification(self, record: VerificationRecord) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO verifications
                    (verification_id, baseline_id, tenant_id, verdict,
                     detail, checked_at, object_meta)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.verification_id,
                    record.baseline_id,
                    record.tenant_id,
                    record.verdict,
                    json.dumps(record.detail),
                    record.checked_at,
                    json.dumps(record.object_meta),
                ),
            )
            self._conn.commit()

    def get_verification(self, verification_id: str) -> Optional[VerificationRecord]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM verifications WHERE verification_id = ?",
                (verification_id,),
            ).fetchone()
        return self._row_to_verification(row) if row else None

    @staticmethod
    def _row_to_verification(row: sqlite3.Row) -> VerificationRecord:
        return VerificationRecord(
            verification_id=row["verification_id"],
            baseline_id=row["baseline_id"],
            tenant_id=row["tenant_id"],
            verdict=row["verdict"],
            detail=json.loads(row["detail"]),
            checked_at=row["checked_at"],
            object_meta=json.loads(row["object_meta"]),
        )

    def clear(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM baselines")
            self._conn.execute("DELETE FROM verifications")
            self._conn.commit()

    def health(self) -> dict[str, Any]:
        try:
            with self._lock:
                self._conn.execute("SELECT 1")
            return {"store": "sqlite", "ok": True}
        except Exception as exc:
            return {"store": "sqlite", "ok": False, "error": str(exc)}


class MemoryStore:
    """In-memory store kept for fast unit tests."""

    def __init__(self) -> None:
        self._baselines: dict[str, BaselineRecord] = {}
        self._verifications: dict[str, VerificationRecord] = {}
        self._lock = Lock()

    def put_baseline(self, record: BaselineRecord) -> None:
        with self._lock:
            self._baselines[record.baseline_id] = record

    def get_baseline(self, baseline_id: str) -> Optional[BaselineRecord]:
        with self._lock:
            return self._baselines.get(baseline_id)

    def find_baseline(self, tenant_id: str, sha256: str) -> Optional[BaselineRecord]:
        with self._lock:
            for rec in self._baselines.values():
                if rec.tenant_id == tenant_id and rec.sha256 == sha256:
                    return rec
        return None

    def put_verification(self, record: VerificationRecord) -> None:
        with self._lock:
            self._verifications[record.verification_id] = record

    def get_verification(self, verification_id: str) -> Optional[VerificationRecord]:
        with self._lock:
            return self._verifications.get(verification_id)

    def clear(self) -> None:
        with self._lock:
            self._baselines.clear()
            self._verifications.clear()


def _build_store():
    backend = os.getenv("IVS_STORE", "sqlite").lower()
    if backend == "memory":
        return MemoryStore()
    return SqliteStore()


store = _build_store()
