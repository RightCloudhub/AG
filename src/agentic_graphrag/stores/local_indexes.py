"""Rebuild local retrieval indexes from durable document checkpoints, without LLMs."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agentic_graphrag.core.ports.capabilities import ProcessLocalIndex
from agentic_graphrag.core.ports.stores import ChunkRecord, DocumentRecord

if TYPE_CHECKING:
    from agentic_graphrag.stores.factory import StoreBundle


def restore_local_indexes(bundle: StoreBundle) -> None:
    local_vector = isinstance(bundle.vector, ProcessLocalIndex)
    local_fulltext = isinstance(bundle.fulltext, ProcessLocalIndex)
    if not (local_vector or local_fulltext):
        return
    with bundle.docs.lock():
        for doc_id, owner in bundle.docs.list_refs():
            doc = bundle.docs.get(doc_id, tenant_id=owner)
            if doc is not None:
                _restore_document(bundle, doc, vector=local_vector, fulltext=local_fulltext)


def _restore_document(
    bundle: StoreBundle, doc: DocumentRecord, *, vector: bool, fulltext: bool
) -> None:
    owner = doc.tenant_id or "default"
    if doc.metadata.get("lifecycle"):
        if vector:
            bundle.vector.delete_by_doc(doc.doc_id, owner)
        if fulltext:
            bundle.fulltext.delete_by_doc(doc.doc_id, owner)
        if isinstance(bundle.graph, ProcessLocalIndex):
            bundle.graph.delete_by_doc(doc.doc_id, owner)
        return
    # First-version CLI exports survive until replacement or worker processing.
    vector = vector and _restore_vectors(bundle, doc)
    fulltext = fulltext and _restore_fulltext(bundle, doc)
    if vector or fulltext:
        bundle.docs.save(doc)


def _restore_vectors(bundle: StoreBundle, doc: DocumentRecord) -> bool:
    owner = doc.tenant_id or "default"
    if not any(c.embedded for c in doc.chunks):
        if _exports_superseded(doc):
            bundle.vector.delete_by_doc(doc.doc_id, owner)
        return False
    chunks = [c for c in doc.chunks if c.enabled and c.embedded and c.embedding]
    bundle.vector.delete_by_doc(doc.doc_id, owner)
    _upsert_all(bundle, chunks)
    _checkpoint(doc, "embedded", bundle.vector)
    return True


def _restore_fulltext(bundle: StoreBundle, doc: DocumentRecord) -> bool:
    owner = doc.tenant_id or "default"
    if not any(c.fulltext_indexed for c in doc.chunks):
        if _exports_superseded(doc):
            bundle.fulltext.delete_by_doc(doc.doc_id, owner)
        return False
    chunks = [c for c in doc.chunks if c.enabled and c.fulltext_indexed]
    bundle.fulltext.delete_by_doc(doc.doc_id, owner)
    _index_all(bundle, chunks)
    _checkpoint(doc, "fulltext_indexed", bundle.fulltext)
    return True


def _upsert_all(bundle: StoreBundle, chunks: list[ChunkRecord]) -> None:
    if chunks and bundle.vector.upsert(chunks) != len(chunks):
        raise RuntimeError("Incomplete local vector recovery")


def _index_all(bundle: StoreBundle, chunks: list[ChunkRecord]) -> None:
    if chunks and bundle.fulltext.index(chunks) != len(chunks):
        raise RuntimeError("Incomplete local fulltext recovery")


def _exports_superseded(doc: DocumentRecord) -> bool:
    return (
        doc.version > 1
        or bool(doc.metadata.get("chunks_initialized"))
        or "index_complete" in doc.metadata
    )


def _checkpoint(doc: DocumentRecord, stage: str, index: object) -> None:
    if not isinstance(index, ProcessLocalIndex):
        return
    recorded = doc.metadata.setdefault("index_generations", {})
    owner = doc.tenant_id or "default"
    # Legacy root workers recorded the raw index token; bound workers prefix it.
    prefix = f"{owner}:" if str(recorded.get(stage, "")).startswith(f"{owner}:") else ""
    recorded[stage] = prefix + index.index_generation
