"""Write-through JSON snapshot for a single-process local memory graph."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from pydantic import BaseModel, ConfigDict

from agentic_graphrag.core.ports.stores import ChunkIdentity, ChunkKey, EntityRecord, RelationRecord
from agentic_graphrag.stores.file_lock import FileMutex
from agentic_graphrag.stores.memory_graph import InMemoryGraphStore, _key


class GraphSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    initialization_complete: bool = True
    index_generation: str
    entities: list[EntityRecord]
    relations: list[RelationRecord]


class LocalGraphStore(InMemoryGraphStore):
    """Persist every mutation before acknowledging it; never depend on shutdown.

    The file mutex prevents lost writes, but reads remain process-local. Use the
    live profile for a separate worker or multiple API processes.
    """

    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path
        self._initialization_complete = True
        self._mutex = FileMutex(path.with_suffix(".lock"))
        with self._mutex.hold():
            self._restore(self._read())
            self.restored_from_snapshot: bool = path.exists() and self._initialization_complete

    def _snapshot(self) -> GraphSnapshot:
        return GraphSnapshot(
            initialization_complete=self._initialization_complete,
            index_generation=self.index_generation,
            entities=list(self._entities.values()),
            relations=list(self._relations.values()),
        )

    def _read(self) -> GraphSnapshot:
        if not self.path.exists():
            return self._snapshot().model_copy(deep=True)
        return GraphSnapshot.model_validate_json(self.path.read_text(encoding="utf-8"))

    def _restore(self, snapshot: GraphSnapshot) -> None:
        self._initialization_complete = snapshot.initialization_complete
        self.index_generation = snapshot.index_generation
        self._entities = {_key(e.tenant_id, e.id): e for e in snapshot.entities}
        self._relations = {_key(r.tenant_id, r.id): r for r in snapshot.relations}
        self._by_name = None
        self._by_entity_name = None

    def _persist(self) -> None:
        temporary: Path | None = None
        try:
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent, delete=False
            ) as handle:
                temporary = Path(handle.name)
                handle.write(self._snapshot().model_dump_json())
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    @contextmanager
    def initialize_snapshot(self) -> Iterator[None]:
        with self._mutex.hold():
            with self._mutation():
                self._initialization_complete = False
            yield
            with self._mutation():
                self._initialization_complete = True

    @contextmanager
    def _mutation(self) -> Iterator[None]:
        with self._mutex.hold():
            previous = self._read()
            self._restore(previous.model_copy(deep=True))
            try:
                yield
                self._persist()
            except BaseException:
                self._restore(previous)
                raise

    def clear(self) -> None:
        with self._mutation():
            super().clear()

    def upsert_entities(self, entities: list[EntityRecord]) -> int:
        with self._mutation():
            return super().upsert_entities(entities)

    def upsert_relations(self, relations: list[RelationRecord]) -> int:
        with self._mutation():
            return super().upsert_relations(relations)

    def rewire_entity(self, drop_id: str, keep_id: str, *, keep_name: str, tenant_id: str) -> None:
        with self._mutation():
            super().rewire_entity(drop_id, keep_id, keep_name=keep_name, tenant_id=tenant_id)

    def delete_entity(self, entity_id: str, *, tenant_id: str) -> None:
        with self._mutation():
            super().delete_entity(entity_id, tenant_id=tenant_id)

    def delete_relation(self, relation_id: str, *, tenant_id: str | None = None) -> bool:
        with self._mutation():
            return super().delete_relation(relation_id, tenant_id=tenant_id)

    def delete_by_doc(self, doc_id: str, tenant_id: str) -> int:
        with self._mutation():
            return super().delete_by_doc(doc_id, tenant_id)

    def delete_chunk_support(self, key: ChunkKey, *, below: ChunkIdentity | None = None) -> int:
        with self._mutation():
            return super().delete_chunk_support(key, below=below)
