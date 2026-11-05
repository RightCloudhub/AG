"""Durable Convert-to-Deep idempotency records (plan L-09).

One row binds (tenant, caller, key) to a payload hash and child query ID before
execution, so JSON and SSE retries, and retries after a restart, never start a
second billed run. A row left running by an earlier process is failed, not
retried: its spend is unknown and the client must choose a new key.
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any
from uuid import uuid4

SECONDS_PER_HOUR = 3600.0
_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversions (
    tenant_id TEXT NOT NULL,
    caller TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    child_query_id TEXT NOT NULL,
    state TEXT NOT NULL,
    boot_id TEXT NOT NULL,
    result TEXT,
    updated_at REAL NOT NULL,
    PRIMARY KEY (tenant_id, caller, idempotency_key)
)
"""


class ConversionState(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class ClaimOutcome(StrEnum):
    STARTED = "started"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    PAYLOAD_CONFLICT = "payload_conflict"


@dataclass(frozen=True)
class ConversionKey:
    tenant_id: str
    caller: str
    idempotency_key: str


@dataclass(frozen=True)
class ConversionClaim:
    outcome: ClaimOutcome
    child_query_id: str
    result: dict[str, Any] | None = None


class ConversionStore:
    def __init__(self, path: Path, *, ttl_hours: float = 24.0) -> None:
        self.path = path
        self.ttl_seconds = ttl_hours * SECONDS_PER_HOUR
        self.boot_id = str(uuid4())
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.execute(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=60, isolation_level=None)

    def claim(self, key: ConversionKey, payload_hash: str, child_query_id: str) -> ConversionClaim:
        """Atomically start a conversion or report what the key already holds."""
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._prune(conn)
                claim = self._claim(conn, key, payload_hash=payload_hash, child=child_query_id)
                conn.execute("COMMIT")
                return claim
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def _claim(
        self,
        conn: sqlite3.Connection,
        key: ConversionKey,
        *,
        payload_hash: str,
        child: str,
    ) -> ConversionClaim:
        row = conn.execute(
            "SELECT payload_hash, child_query_id, state, boot_id, result FROM conversions "
            "WHERE tenant_id = ? AND caller = ? AND idempotency_key = ?",
            (key.tenant_id, key.caller, key.idempotency_key),
        ).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO conversions VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?)",
                (
                    key.tenant_id,
                    key.caller,
                    key.idempotency_key,
                    payload_hash,
                    child,
                    ConversionState.RUNNING.value,
                    self.boot_id,
                    time.time(),
                ),
            )
            return ConversionClaim(ClaimOutcome.STARTED, child)
        stored_hash, stored_child, state, boot_id, result = row
        if stored_hash != payload_hash:
            return ConversionClaim(ClaimOutcome.PAYLOAD_CONFLICT, stored_child)
        if state == ConversionState.COMPLETED:
            return ConversionClaim(ClaimOutcome.COMPLETED, stored_child, json.loads(result))
        if state == ConversionState.RUNNING and boot_id == self.boot_id:
            return ConversionClaim(ClaimOutcome.IN_PROGRESS, stored_child)
        if state == ConversionState.RUNNING:
            self._write(conn, key, ConversionState.FAILED)
        return ConversionClaim(ClaimOutcome.FAILED, stored_child)

    def complete(self, key: ConversionKey, result: dict[str, Any]) -> None:
        with closing(self._connect()) as conn:
            self._write(conn, key, ConversionState.COMPLETED, result=json.dumps(result))

    def fail(self, key: ConversionKey) -> None:
        with closing(self._connect()) as conn:
            self._write(conn, key, ConversionState.FAILED)

    @staticmethod
    def _write(
        conn: sqlite3.Connection,
        key: ConversionKey,
        state: ConversionState,
        *,
        result: str | None = None,
    ) -> None:
        conn.execute(
            "UPDATE conversions SET state = ?, result = ?, updated_at = ? "
            "WHERE tenant_id = ? AND caller = ? AND idempotency_key = ?",
            (
                state.value,
                result,
                time.time(),
                key.tenant_id,
                key.caller,
                key.idempotency_key,
            ),
        )

    def _prune(self, conn: sqlite3.Connection) -> None:
        """Terminal rows expire; a running row never does."""
        conn.execute(
            "DELETE FROM conversions WHERE state != ? AND updated_at < ?",
            (ConversionState.RUNNING.value, time.time() - self.ttl_seconds),
        )
