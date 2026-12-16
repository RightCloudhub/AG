"""Bind existing repository ports to a single authorized knowledge scope."""

from collections.abc import Sequence

from agentic_graphrag.core.knowledge import KnowledgeScope
from agentic_graphrag.core.ports.capabilities import ModelVectorSearch, VectorModelRebuild
from agentic_graphrag.core.ports.document_ops_store import DocumentOpsStore
from agentic_graphrag.core.ports.visibility import (
    ChunkRef,
    ChunkVisibility,
    StageStates,
    current_stages,
)
from agentic_graphrag.stores.factory import StoreBundle
from agentic_graphrag.stores.scope_codec import ScopeBinding
from agentic_graphrag.stores.scoped_doc_ops import ScopedDocOpsStore
from agentic_graphrag.stores.scoped_documents import ScopedDocStore
from agentic_graphrag.stores.scoped_graph import ScopedGraphStore
from agentic_graphrag.stores.scoped_indexes import (
    ScopedFulltextStore,
    ScopedModelVectorStore,
    ScopedVectorStore,
)


class ScopedChunkVisibility:
    """Bind chunk visibility lookups to the knowledge scope's encoded owner key."""

    def __init__(self, visibility: ChunkVisibility, binding: ScopeBinding) -> None:
        self.visibility = visibility
        self.binding = binding

    def generation(self, tenant_id: str) -> int:
        return self.visibility.generation(self.binding.check(tenant_id))

    def visible(self, tenant_id: str, refs: Sequence[ChunkRef]) -> set[ChunkRef]:
        return self.visibility.visible(self.binding.check(tenant_id), refs)

    def current_revisions(
        self, tenant_id: str, refs: Sequence[ChunkRef]
    ) -> dict[ChunkRef, tuple[int, int]]:
        return self.visibility.current_revisions(self.binding.check(tenant_id), refs)

    def current_stages(self, tenant_id: str, refs: Sequence[ChunkRef]) -> StageStates:
        return current_stages(self.visibility, self.binding.check(tenant_id), refs)


def scope_bundle(
    bundle: StoreBundle, scope: KnowledgeScope, *, generation: str = "1", read_only: bool = False
) -> StoreBundle:
    if isinstance(bundle.graph, ScopedGraphStore):
        binding = bundle.graph.binding
        if (binding.scope, binding.generation, binding.read_only) != (scope, generation, read_only):
            raise ValueError("Cannot rebind an already scoped bundle")
        return bundle
    binding = ScopeBinding(scope, generation, read_only)
    binding.check()
    vector_type = (
        ScopedModelVectorStore
        if isinstance(bundle.vector, (VectorModelRebuild, ModelVectorSearch))
        else ScopedVectorStore
    )
    docs = (
        ScopedDocOpsStore(bundle.docs, binding)
        if isinstance(bundle.docs, DocumentOpsStore)
        else ScopedDocStore(bundle.docs, binding)
    )
    return StoreBundle(
        graph=ScopedGraphStore(bundle.graph, binding),
        vector=vector_type(bundle.vector, binding),
        fulltext=ScopedFulltextStore(bundle.fulltext, binding),
        docs=docs,
        graph_backend=bundle.graph_backend,
        vector_backend=bundle.vector_backend,
        visibility=ScopedChunkVisibility(bundle.visibility, binding),
    )
