"""Fence every graph edge before traversal, retaining independently visible support."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from agentic_graphrag.core.ports.stores import EntityRecord, PathRecord, RelationRecord
from agentic_graphrag.core.ports.visibility import (
    ChunkRef,
    ChunkVisibility,
    StageStates,
    current_stages,
    stage_is_current,
)


def _ref(source: dict[str, Any]) -> ChunkRef:
    return str(source.get("doc_id") or ""), str(source.get("chunk_id") or "")


def _current(
    source: dict[str, Any],
    shown: set[ChunkRef],
    revisions: dict[ChunkRef, tuple[int, int]],
    *,
    stages: StageStates,
) -> bool:
    ref = _ref(source)
    if ref not in shown:
        return False
    if not stage_is_current(stages, ref, stage="graph", generation=source.get("generation")):
        return False
    current = revisions.get(ref)
    if current is None:
        return True
    return (int(source.get("doc_version") or 1), int(source.get("revision") or 1)) == current


def visible_relations(
    relations: Iterable[RelationRecord], visibility: ChunkVisibility, tenant_id: str
) -> dict[str, RelationRecord]:
    rows = list(relations)
    refs = sorted({_ref(source) for rel in rows for source in rel.sources})
    shown = visibility.visible(tenant_id, refs)
    revisions = visibility.current_revisions(tenant_id, refs)
    stages = current_stages(visibility, tenant_id, refs)
    out = {}
    for rel in rows:
        sources = [s for s in rel.sources if _current(s, shown, revisions, stages=stages)]
        if sources or not rel.sources:
            out[rel.id] = replace(rel, sources=sources)
    return out


def visible_edges(
    rows: list[tuple[RelationRecord, EntityRecord]], visibility: ChunkVisibility, tenant_id: str
) -> list[tuple[RelationRecord, EntityRecord]]:
    current = visible_relations((r for r, _ in rows), visibility, tenant_id)
    return [(current[r.id], entity) for r, entity in rows if r.id in current]


def visible_paths(
    rows: list[PathRecord], visibility: ChunkVisibility, tenant_id: str
) -> list[PathRecord]:
    current = visible_relations((r for p in rows for r in p.relations), visibility, tenant_id)
    return [
        replace(path, relations=[current[r.id] for r in path.relations])
        for path in rows
        if all(r.id in current for r in path.relations)
    ]
