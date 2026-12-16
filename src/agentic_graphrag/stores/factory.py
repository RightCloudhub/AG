"""Store factory / composition root (P2-ARCH-02).

Centralizes backend selection so CLI and API share the same wiring.
Application code depends on ``GraphStore`` / ``VectorStore`` / … protocols,
not on Neo4j or Qdrant client types.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from agentic_graphrag.config import AppConfig, Settings, get_config, get_settings, resolve_path
from agentic_graphrag.core.ports.capabilities import Closable, SnapshotLoader
from agentic_graphrag.core.ports.stores import DocStore, FulltextStore, GraphStore, VectorStore
from agentic_graphrag.core.ports.visibility import AllVisible, ChunkVisibility
from agentic_graphrag.stores.chunk_visibility import chunk_visibility_for
from agentic_graphrag.stores.doc_store import FileDocStore, InMemoryDocStore
from agentic_graphrag.stores.fulltext_shared import SharedFileBM25Store
from agentic_graphrag.stores.fulltext_store import BM25FulltextStore
from agentic_graphrag.stores.memory_graph import InMemoryGraphStore
from agentic_graphrag.stores.vector_store import InMemoryVectorStore


class GraphBackend(StrEnum):
    MEMORY = "memory"
    NEO4J = "neo4j"


class VectorBackend(StrEnum):
    MEMORY = "memory"
    QDRANT = "qdrant"


class FulltextBackend(StrEnum):
    """``process``: in-memory BM25 seeded from the snapshot once at start.
    ``shared_file``: BM25 synchronised through the snapshot file (API + worker)."""

    PROCESS = "process"
    SHARED_FILE = "shared_file"


@dataclass
class StoreBundle:
    """Process-local set of repository implementations."""

    graph: GraphStore
    vector: VectorStore
    fulltext: FulltextStore
    docs: DocStore
    graph_backend: GraphBackend
    vector_backend: VectorBackend
    # C-04: authoritative chunk visibility + persisted tenant generation. Defaults to
    # serving everything so hand-built bundles keep working; create_bundle wires it.
    visibility: ChunkVisibility = field(default_factory=AllVisible)

    def close(self) -> None:
        if isinstance(self.graph, Closable):
            self.graph.close()
        self.vector.close()


def create_graph_store(
    backend: GraphBackend | Literal["memory", "neo4j"] = GraphBackend.MEMORY,
    *,
    settings: Settings | None = None,
    ping: bool = True,
) -> tuple[GraphStore, GraphBackend]:
    """Construct a GraphStore. Raises on Neo4j connectivity failure when requested."""
    backend = GraphBackend(backend)
    settings = settings or get_settings()
    if backend is GraphBackend.MEMORY:
        return InMemoryGraphStore(), GraphBackend.MEMORY

    from agentic_graphrag.stores.neo4j_store import Neo4jGraphStore

    store = Neo4jGraphStore(settings.neo4j_uri, settings.neo4j_user, settings.neo4j_password)
    if ping:
        store.ping()
    return store, GraphBackend.NEO4J


def create_vector_store(
    backend: VectorBackend | Literal["memory", "qdrant"] = VectorBackend.MEMORY,
    *,
    settings: Settings | None = None,
    ping: bool = False,
) -> tuple[VectorStore, VectorBackend]:
    """Construct a VectorStore. With ``ping=True`` Qdrant must be reachable."""
    backend = VectorBackend(backend)
    settings = settings or get_settings()
    if backend is VectorBackend.MEMORY:
        return InMemoryVectorStore(), VectorBackend.MEMORY

    from agentic_graphrag.stores.vector_store import QdrantVectorStore

    store = QdrantVectorStore(settings.qdrant_url, settings.qdrant_collection)
    if ping:
        store.ping()
    return store, VectorBackend.QDRANT


def create_fulltext_store(
    backend: FulltextBackend | Literal["process", "shared_file"] = FulltextBackend.PROCESS,
    *,
    path: str | Path | None = None,
) -> FulltextStore:
    if FulltextBackend(backend) is FulltextBackend.SHARED_FILE:
        if path is None:
            raise ValueError("shared_file fulltext backend needs a snapshot path")
        return SharedFileBM25Store(path)
    return BM25FulltextStore()


def bm25_snapshot_path(cfg: AppConfig) -> Path:
    return resolve_path(f"{cfg.paths.indexes_dir}/bm25.json")


def _open_fulltext(cfg: AppConfig, backend: FulltextBackend, *, load: bool) -> FulltextStore:
    if backend is FulltextBackend.SHARED_FILE:
        return create_fulltext_store(backend, path=bm25_snapshot_path(cfg))
    fulltext = create_fulltext_store()
    if load:
        _try_load_bm25(fulltext, cfg)
    return fulltext


def create_doc_store(
    *,
    root: str | Path | None = None,
    memory: bool = False,
    cfg: AppConfig | None = None,
) -> DocStore:
    if memory:
        return InMemoryDocStore()
    if root is not None:
        return FileDocStore(resolve_path(root))
    from agentic_graphrag.config import runtime_dir

    return FileDocStore(runtime_dir(cfg or get_config()) / "docs")


def create_bundle(
    graph_backend: GraphBackend | Literal["memory", "neo4j"],
    vector_backend: VectorBackend | Literal["memory", "qdrant"],
    *,
    cfg: AppConfig | None = None,
    settings: Settings | None = None,
    load_bm25: bool = True,
    load_embeddings: bool = True,
    fulltext_backend: FulltextBackend = FulltextBackend.PROCESS,
    persist_local: bool | None = None,
) -> StoreBundle:
    """Build exactly the requested backends. Never falls back silently.

    Live backends are pinged; a failure raises. Mixed combinations (e.g. Neo4j +
    memory vectors) are legal here but should be chosen through a declared
    profile (``agentic_graphrag.bootstrap``), not reached by accident.
    """
    cfg = cfg or get_config()
    settings = settings or get_settings()
    persist_local = settings.persist_local_stores if persist_local is None else persist_local
    graph, g_backend = create_graph_store(graph_backend, settings=settings, ping=True)
    try:
        vector, v_backend = create_vector_store(vector_backend, settings=settings, ping=True)
    except Exception:
        if isinstance(graph, Closable):
            graph.close()
        raise
    fulltext = _open_fulltext(cfg, FulltextBackend(fulltext_backend), load=load_bm25)
    docs = create_doc_store(cfg=cfg)
    # Embeddings snapshot only seeds a process-local vector store; Qdrant is durable.
    if load_embeddings and v_backend is VectorBackend.MEMORY:
        _try_load_embeddings(vector, cfg)
    bundle = StoreBundle(
        graph=graph,
        vector=vector,
        fulltext=fulltext,
        docs=docs,
        graph_backend=g_backend,
        vector_backend=v_backend,
        visibility=chunk_visibility_for(docs),
    )
    if persist_local:
        _open_local_stores(bundle, cfg)
    return bundle


def _open_local_stores(bundle: StoreBundle, cfg: AppConfig) -> None:
    from agentic_graphrag.config import runtime_dir
    from agentic_graphrag.stores.local_graph import LocalGraphStore
    from agentic_graphrag.stores.local_indexes import restore_local_indexes

    try:
        if bundle.graph_backend is GraphBackend.MEMORY:
            bundle.graph = LocalGraphStore(runtime_dir(cfg) / "graph.json")
        restore_local_indexes(bundle)
    except Exception:
        bundle.close()
        raise


def create_offline_bundle(
    *,
    cfg: AppConfig | None = None,
    settings: Settings | None = None,
    load_bm25: bool = True,
    load_embeddings: bool = True,
) -> StoreBundle:
    """Default offline bundle: memory graph + memory vectors + BM25 + file docs."""
    return create_bundle(
        GraphBackend.MEMORY,
        VectorBackend.MEMORY,
        cfg=cfg,
        settings=settings,
        load_bm25=load_bm25,
        load_embeddings=load_embeddings,
    )


def _try_load_bm25(fulltext: FulltextStore, cfg: AppConfig) -> None:
    ft_path = bm25_snapshot_path(cfg)
    if isinstance(fulltext, SnapshotLoader) and ft_path.exists():
        fulltext.load(str(ft_path))


def _try_load_embeddings(vector: VectorStore, cfg: AppConfig) -> None:
    emb_path = resolve_path(f"{cfg.paths.indexes_dir}/embeddings.jsonl")
    if not emb_path.exists():
        return
    import json

    from agentic_graphrag.core.ports.stores import ChunkRecord

    chunks: list[Any] = []
    for line in emb_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        item = json.loads(line)
        chunks.append(
            ChunkRecord(
                chunk_id=item["chunk_id"],
                doc_id=item["doc_id"],
                text=item["text"],
                index=item.get("index", 0),
                tenant_id=str(
                    item.get("tenant_id") or (item.get("metadata") or {}).get("tenant_id") or ""
                ),
                embedding_model=str(item.get("embedding_model") or ""),
                embedding=item.get("embedding"),
            )
        )
    if chunks:
        vector.upsert(chunks)


def create_live_bundle(
    *,
    cfg: AppConfig | None = None,
    settings: Settings | None = None,
    allow_memory_graph_fallback: bool = False,
) -> StoreBundle:
    """Live backends: Neo4j + Qdrant (+ BM25). Fails fast; no implicit fallback.

    ``allow_memory_graph_fallback`` is kept only for backwards compatibility and
    must be ``False``. Declare ``AGR_PROFILE=offline`` or ``hybrid`` instead.
    """
    if allow_memory_graph_fallback:
        raise ValueError(
            "implicit memory-graph fallback was removed; choose a profile "
            "(AGR_PROFILE=offline|hybrid) instead"
        )
    return create_bundle(
        GraphBackend.NEO4J,
        VectorBackend.QDRANT,
        cfg=cfg,
        settings=settings,
        load_embeddings=False,
    )
