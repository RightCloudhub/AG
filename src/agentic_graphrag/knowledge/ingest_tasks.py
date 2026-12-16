"""Persistent ingest task state machine (ENT-02 / ENT-05)."""

from __future__ import annotations

import builtins
import json
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from agentic_graphrag.core.constants import DEFAULT_PAGE_SIZE
from agentic_graphrag.core.enums import IngestStatus as IngestStatus
from agentic_graphrag.stores.file_lock import FileMutex


class LeaseLost(RuntimeError):
    """Another worker took this task over; stop without reporting a failure."""


_ALLOWED_TRANSITIONS = {
    IngestStatus.PARTIAL: {IngestStatus.QUEUED},
    IngestStatus.FAILED: {IngestStatus.QUEUED},
    IngestStatus.QUEUED: {IngestStatus.EXTRACTING, IngestStatus.FAILED},
    # EXTRACTING → QUEUED is the crash-recovery path: a worker killed mid-task
    # would otherwise leave it EXTRACTING forever, invisible to ``pending()``
    # and to any retry (docs/design/BUSINESS_LOGIC.md BL-06).
    IngestStatus.EXTRACTING: {
        IngestStatus.PARTIAL,
        IngestStatus.REVIEW,
        IngestStatus.DONE,
        IngestStatus.FAILED,
        IngestStatus.QUEUED,
    },
    IngestStatus.REVIEW: {IngestStatus.DONE, IngestStatus.FAILED},
}

# A task claimed for longer than this — without a heartbeat — is presumed
# abandoned by a dead worker.
DEFAULT_STALE_SECONDS = 900.0
_REQUEUE_MESSAGE = "Requeued after stale extraction"


@dataclass
class IngestTask:
    id: str
    tenant_id: str
    docs: list[dict[str, str]]
    status: IngestStatus = IngestStatus.QUEUED
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    message: str = ""
    # Lease holder: the worker token that claimed this task. Empty when unclaimed.
    owner: str = ""
    counts: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> IngestTask:
        return cls(
            id=str(value.get("id") or uuid.uuid4()),
            tenant_id=str(value.get("tenant_id") or "default"),
            docs=list(value.get("docs") or []),
            status=IngestStatus(value.get("status") or IngestStatus.QUEUED),
            created_at=float(value.get("created_at") or time.time()),
            updated_at=float(value.get("updated_at") or time.time()),
            message=str(value.get("message") or ""),
            owner=str(value.get("owner") or ""),
            counts=dict(value.get("counts") or {}),
        )


class IngestTaskStore:
    """JSONL task journal serialized across threads and processes."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else None
        self._tasks: dict[str, IngestTask] = {}
        self._mutex = FileMutex(self.path.with_suffix(".lock") if self.path else None)
        if self.path and self.path.exists():
            self._load()

    @contextmanager
    def _locked(self) -> Iterator[None]:
        with self._mutex.hold():
            if self.path and self.path.exists():
                self._load()
            yield

    def create(
        self, tenant_id: str, docs: list[dict[str, str]], *, task_id: str | None = None
    ) -> IngestTask:
        status = IngestStatus.QUEUED if docs else IngestStatus.EMPTY
        task = IngestTask(
            id=task_id or str(uuid.uuid4()),
            tenant_id=tenant_id,
            docs=docs,
            status=status,
            message="Queued for background indexing" if docs else "No documents received",
        )
        with self._locked():
            if existing := self._tasks.get(task.id):
                if existing.tenant_id != tenant_id or existing.docs != docs:
                    raise ValueError("Task ID already exists with different contents or scope")
                return IngestTask.from_dict(existing.to_dict())
            self._tasks[task.id] = task
            self._persist(task)
        return task

    def ensure(
        self, tenant_id: str, docs: builtins.list[dict[str, str]], *, task_id: str
    ) -> IngestTask:
        """Create ``task_id`` unless it exists: idempotent dispatch of pending work (K-04)."""
        with self._locked():
            existing = self._tasks.get(task_id)
            if existing is not None:
                return IngestTask.from_dict(existing.to_dict())
            return self.create(tenant_id, docs, task_id=task_id)

    def update_docs(self, task_id: str, docs: builtins.list[dict[str, str]]) -> None:
        """Record per-document outcomes (e.g. provisional → canonical IDs) on a task."""
        with self._locked():
            task = self._tasks.get(task_id)
            if task is None:
                raise KeyError(task_id)
            task.docs = [dict(row) for row in docs]
            task.updated_at = time.time()
            self._persist(task)

    def get(self, task_id: str, *, tenant_id: str | None = None) -> IngestTask | None:
        with self._locked():
            task = self._tasks.get(task_id)
            if task is None or (tenant_id is not None and task.tenant_id != tenant_id):
                return None
            return IngestTask.from_dict(task.to_dict())

    def list(
        self, *, tenant_id: str | None = None, limit: int = DEFAULT_PAGE_SIZE, offset: int = 0
    ) -> tuple[list[IngestTask], int]:
        """Return a tenant-scoped page, newest first, and its exact total."""
        with self._locked():
            tasks = [
                task
                for task in self._tasks.values()
                if tenant_id is None or task.tenant_id == tenant_id
            ]
            tasks.sort(key=lambda task: (task.created_at, task.id), reverse=True)
            total = len(tasks)
            page = tasks[max(0, offset) : max(0, offset) + max(1, limit)]
            return [IngestTask.from_dict(task.to_dict()) for task in page], total

    def pending(self, limit: int = 10) -> builtins.list[IngestTask]:
        with self._locked():
            tasks = [t for t in self._tasks.values() if t.status == IngestStatus.QUEUED]
        tasks.sort(key=lambda task: task.created_at)
        return [IngestTask.from_dict(task.to_dict()) for task in tasks[:limit]]

    def requeue_stale(
        self,
        *,
        stale_seconds: float = DEFAULT_STALE_SECONDS,
        exclude_owner: str | None = None,
        tenant_id: str | None = None,
    ) -> builtins.list[str]:
        """Requeue abandoned tasks while holding the same lock as heartbeats.

        The age check and transition are one critical section. A heartbeat that
        arrives after the scan cannot be overwritten by a stale lease decision.
        """
        cutoff = time.time() - max(0.0, stale_seconds)
        with self._locked():
            stale = [
                task.id
                for task in self._tasks.values()
                if (tenant_id is None or task.tenant_id == tenant_id)
                if _is_abandoned(task, cutoff=cutoff, exclude_owner=exclude_owner)
            ]
            for task_id in stale:
                self.transition(task_id, IngestStatus.QUEUED, message=_REQUEUE_MESSAGE, owner="")
            return stale

    def touch(self, task_id: str, *, owner: str | None = None) -> bool:
        """Heartbeat: mark a task as still being worked on.

        Without it ``requeue_stale`` cannot tell a dead worker from a slow one
        and would reclaim a task that is still in flight. Returns False when the
        task is gone or the lease belongs to a different worker.
        """
        with self._locked():
            task = self._tasks.get(task_id)
            if task is None:
                return False
            if owner is not None and task.owner and task.owner != owner:
                return False
            task.updated_at = time.time()
            if owner is not None:
                task.owner = owner
            self._persist(task)
            return True

    def transition(
        self,
        task_id: str,
        status: IngestStatus,
        *,
        message: str = "",
        owner: str | None = None,
        counts: dict[str, int] | None = None,
    ) -> IngestTask:
        """Move a task to ``status``. ``owner`` replaces the lease when given."""
        with self._locked():
            task = self._tasks.get(task_id)
            if task is None:
                raise KeyError(task_id)
            if task.status == IngestStatus.EXTRACTING and owner and task.owner != owner:
                raise ValueError("Task lease lost")
            if counts is not None:
                task.counts = counts
            current = IngestStatus(task.status)
            allowed = _ALLOWED_TRANSITIONS.get(current, set())
            if status not in allowed:
                raise ValueError(f"Invalid ingest transition: {current.value} -> {status.value}")
            task.status = status
            task.updated_at = time.time()
            task.message = message
            if owner is not None:
                task.owner = owner
            self._persist(task)
            return IngestTask.from_dict(task.to_dict())

    def remap_documents(self, mapping: dict[str, str], *, tenant_id: str) -> None:
        """Keep queued tasks attached to UUID identities after the legacy migration."""
        with self._locked():
            for task in self._tasks.values():
                if task.tenant_id != tenant_id:
                    continue
                for row in task.docs:
                    row["doc_id"] = mapping.get(row["doc_id"], row["doc_id"])
                self._persist(task)

    def _load(self) -> None:
        assert self.path is not None
        for line in self.path.read_text(encoding="utf-8").splitlines():
            try:
                task = IngestTask.from_dict(json.loads(line))
            except (json.JSONDecodeError, TypeError, ValueError):
                continue
            self._tasks[task.id] = task

    def _persist(self, task: IngestTask) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(task.to_dict(), ensure_ascii=False) + "\n")


def _is_abandoned(task: IngestTask, *, cutoff: float, exclude_owner: str | None) -> bool:
    """True when a claimed task has stopped reporting and is not ours."""
    if task.status != IngestStatus.EXTRACTING:
        return False
    if task.updated_at >= cutoff:
        return False
    return exclude_owner is None or task.owner != exclude_owner
