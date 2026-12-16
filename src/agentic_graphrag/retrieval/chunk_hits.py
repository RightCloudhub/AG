"""Chunk-hits to Candidate construction shared by the vector/fulltext retrievers."""

from __future__ import annotations

from collections.abc import Iterable

from agentic_graphrag.core.evidence import Candidate, CandidateSource, Citation
from agentic_graphrag.core.ports.stores import ChunkRecord

CITATION_SPAN_CHARS = 200


def candidates_from_chunk_hits(
    hits: Iterable[tuple[ChunkRecord, float]], *, source: CandidateSource
) -> list[Candidate]:
    """Wrap store chunk hits as Candidates (rank metadata + citation span)."""
    out: list[Candidate] = []
    stage = (
        "vector" if source in (CandidateSource.VECTOR, CandidateSource.VECTOR_CHUNK) else "fulltext"
    )
    for rank, (chunk, score) in enumerate(hits):
        doc_version = int(chunk.metadata.get("document_version") or 1)
        out.append(
            Candidate(
                id=chunk.chunk_id,
                source=source,
                content=chunk.text,
                score=float(score),
                structured={"doc_id": chunk.doc_id, "index": chunk.index},
                citations=[
                    Citation(
                        doc_id=chunk.doc_id,
                        chunk_id=chunk.chunk_id,
                        span=chunk.text[:CITATION_SPAN_CHARS],
                        doc_version=doc_version,
                        chunk_revision=chunk.revision,
                        index_stage=stage,
                        stage_generation=chunk.identity(stage).generation,
                        canonical_passage_id=chunk.metadata.get("canonical_passage_id"),
                        content_sha256=chunk.metadata.get("content_sha256"),
                    )
                ],
                metadata={
                    "rank": rank,
                    "doc_version": doc_version,
                    "chunk_revision": chunk.revision,
                    "breadcrumb": chunk.metadata.get("breadcrumb")
                    or chunk.metadata.get("heading_path")
                    or [],
                    "canonical_passage_id": chunk.metadata.get("canonical_passage_id"),
                },
            )
        )
    return out
