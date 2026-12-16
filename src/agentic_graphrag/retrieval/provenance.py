"""Edge → source-chunk provenance for graph candidates (ARCH_OPTIMIZATION_V2 O-6).

``RelationRecord.sources`` already carries ``{doc_id, chunk_id, span}`` written
at graph-build time (``knowledge/graph_builder.py``) and persisted by Neo4j.
Graph retrieval used to drop it; these helpers surface it on the candidate so
generation / NLI can check a graph fact against its original text.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from agentic_graphrag.core.evidence import Citation
from agentic_graphrag.core.ports.stores import RelationRecord

MAX_SOURCES_PER_EDGE = 3


def source_citations(relations: Iterable[RelationRecord]) -> list[Citation]:
    """Unique (doc_id, chunk_id) citations for ``relations``, in order."""
    out: list[Citation] = []
    seen: set[tuple[str, str]] = set()
    for rel in relations:
        for cite in _edge_citations(rel):
            key = (cite.doc_id or "", cite.chunk_id or "")
            if key not in seen:
                seen.add(key)
                out.append(cite)
    return out


def _edge_citations(rel: RelationRecord) -> list[Citation]:
    return [
        _source_citation(src, rel.id)
        for src in list(rel.sources or [])[:MAX_SOURCES_PER_EDGE]
        if src.get("chunk_id")
    ]


def _source_citation(src: dict[str, Any], relation_id: str) -> Citation:
    raw_version = src.get("doc_version") or src.get("document_version")
    return Citation(
        doc_id=str(src.get("doc_id") or "") or None,
        chunk_id=str(src["chunk_id"]),
        relation_id=relation_id or None,
        span=src.get("span") or None,
        doc_version=int(raw_version or 1),
        chunk_revision=int(src.get("revision") or 1),
        stage_generation=int(src["generation"]) if "generation" in src else None,
        index_stage="graph",
        canonical_passage_id=src.get("canonical_passage_id"),
        content_sha256=src.get("content_sha256"),
    )


def source_chunk_ids(citations: Iterable[Citation]) -> list[str]:
    return [c.chunk_id for c in citations if c.chunk_id]
