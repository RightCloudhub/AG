"""Scope-bound DocumentOpsStore proxy so KB-scoped services retain full doc ops."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

from agentic_graphrag.core.ports.document_ops import (
    ChunkPatch,
    Command,
    CommandOutcome,
    DocOperation,
    DocumentQuery,
    Fence,
    SourceArtifact,
)
from agentic_graphrag.core.ports.document_ops_store import BlobStore, DocumentOpsStore
from agentic_graphrag.core.ports.stores import ChunkRecord, DocumentRecord
from agentic_graphrag.stores.scope_codec import ScopeBinding
from agentic_graphrag.stores.scoped_documents import ScopedDocStore


class ScopedBlobStore:
    def __init__(self, blobs: BlobStore, binding: ScopeBinding) -> None:
        self._blobs = blobs
        self._binding = binding

    def put(self, tenant_id: str, data: bytes) -> str:
        return self._blobs.put(self._binding.check(tenant_id, write=True), data)

    def read(self, tenant_id: str, sha256: str) -> bytes:
        return self._blobs.read(self._binding.check(tenant_id), sha256)

    def exists(self, tenant_id: str, sha256: str) -> bool:
        return self._blobs.exists(self._binding.check(tenant_id), sha256)


class ScopedDocOpsStore(ScopedDocStore):
    """ScopedDocStore extended with DocumentOpsStore when backed by a durable store."""

    def __init__(self, store: DocumentOpsStore, binding: ScopeBinding) -> None:
        super().__init__(store, binding)  # type: ignore[arg-type]
        self._ops = store
        self._artifacts = ScopedBlobStore(store.artifacts, binding)

    @property
    def artifacts(self) -> BlobStore:
        return self._artifacts

    def acquire_lease(self, ref: tuple[str, str], *, owner: str, ttl: float) -> Fence | None:
        tenant, doc_id = ref
        return self._ops.acquire_lease(
            (self.binding.check(tenant, write=True), doc_id), owner=owner, ttl=ttl
        )

    def renew_lease(self, fence: Fence, *, ttl: float) -> bool:
        return self._ops.renew_lease(fence, ttl=ttl)

    def release_lease(self, fence: Fence) -> None:
        self._ops.release_lease(fence)

    def fence_valid(self, fence: Fence) -> bool:
        return self._ops.fence_valid(fence)

    def bump_generation(self, tenant_id: str) -> int:
        return self._ops.bump_generation(self.binding.check(tenant_id, write=True))

    def tenant_generation(self, tenant_id: str) -> int:
        return self._ops.tenant_generation(self.binding.check(tenant_id))

    def _scope_command(self, command: Command) -> Command:
        owner = self.binding.check(command.scope.tenant_id, write=True)
        return replace(
            command,
            scope=replace(command.scope, tenant_id=owner),
            op=replace(command.op, tenant_id=owner),
        )

    def apply_chunk_patch(
        self,
        patch: ChunkPatch,
        command: Command,
        respond: Callable[[ChunkRecord, DocOperation], dict[str, Any]],
    ) -> CommandOutcome:
        owner = self.binding.check(patch.tenant_id, write=True)
        return self._ops.apply_chunk_patch(
            replace(patch, tenant_id=owner), self._scope_command(command), respond
        )

    def record_command(
        self, command: Command, respond: Callable[[DocOperation], dict[str, Any]]
    ) -> CommandOutcome:
        return self._ops.record_command(self._scope_command(command), respond)

    def stage_parse(self, op: DocOperation, reservations: list[dict[str, str]]) -> None:
        owner = self.binding.check(op.tenant_id, write=True)
        self._ops.stage_parse(replace(op, tenant_id=owner), reservations)

    def get_op(self, op_id: str) -> DocOperation | None:
        return self._ops.get_op(op_id)

    def undispatched_ops(self, limit: int) -> list[DocOperation]:
        return self._ops.undispatched_ops(limit)

    def doc_ops(self, tenant_id: str, doc_ids: list[str]) -> list[DocOperation]:
        return self._ops.doc_ops(self.binding.check(tenant_id), doc_ids)

    def update_op(self, op_id: str, **fields: Any) -> None:
        self._ops.update_op(op_id, **fields)

    def set_reservations(self, op_id: str, *, state: str, error: str = "") -> None:
        self._ops.set_reservations(op_id, state=state, error=error)

    def mutation_seq(self, tenant_id: str, doc_id: str) -> int:
        return self._ops.mutation_seq(self.binding.check(tenant_id), doc_id)

    def commit_chunk_stage(self, chunk: ChunkRecord, *, fence: Fence, doc: DocumentRecord) -> bool:
        return self._ops.commit_chunk_stage(
            self.binding.encode(chunk), fence=fence, doc=self.binding.encode(doc)
        )

    def record_source(self, ref: tuple[str, str, int], artifact: SourceArtifact) -> None:
        tenant, doc_id, version = ref
        self._ops.record_source((self.binding.check(tenant, write=True), doc_id, version), artifact)

    def source_for(self, ref: tuple[str, str, int]) -> SourceArtifact | None:
        tenant, doc_id, version = ref
        return self._ops.source_for((self.binding.check(tenant), doc_id, version))

    def stage_content(
        self, op_id: str, ref: tuple[str, str], parsed: tuple[str, dict[str, Any]]
    ) -> None:
        tenant, doc_id = ref
        self._ops.stage_content(op_id, (self.binding.check(tenant, write=True), doc_id), parsed)

    def staged_content(self, op_id: str) -> tuple[str, dict[str, Any]] | None:
        return self._ops.staged_content(op_id)

    def list_documents(self, query: DocumentQuery) -> tuple[list[dict[str, Any]], int]:
        owner = self.binding.check(query.tenant_id)
        return self._ops.list_documents(replace(query, tenant_id=owner))

    def document_row(self, tenant_id: str, doc_id: str) -> dict[str, Any] | None:
        return self._ops.document_row(self.binding.check(tenant_id), doc_id)

    def list_chunk_rows(
        self, ref: tuple[str, str], page: tuple[int, int]
    ) -> tuple[list[dict[str, Any]], int]:
        tenant, doc_id = ref
        return self._ops.list_chunk_rows((self.binding.check(tenant), doc_id), page)

    def chunk_detail_row(self, ref: tuple[str, str, str]) -> tuple[dict[str, Any], str] | None:
        tenant, doc_id, chunk_id = ref
        return self._ops.chunk_detail_row((self.binding.check(tenant), doc_id, chunk_id))
