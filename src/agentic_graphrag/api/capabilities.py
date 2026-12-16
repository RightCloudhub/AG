"""Shared feature capability projection for API-key and Cookie entry points."""


def document_capabilities(svc: object, *, operator: bool) -> dict[str, bool]:
    durable = queued = False
    if svc is not None:
        from agentic_graphrag.app.query_service import QueryService
        from agentic_graphrag.core.ports.document_ops_store import DocumentOpsStore

        durable = isinstance(svc, QueryService) and isinstance(svc.bundle.docs, DocumentOpsStore)
        queued = durable and isinstance(svc, QueryService) and svc.ingest_tasks is not None
    return {
        "documents": operator and durable,
        "chunk_mutations": operator and queued,
        "document_reparse": operator and queued,
        "parse_async": operator and queued,
    }


def query_capabilities(svc: object, *, role: str) -> dict[str, bool]:
    operator = role in {"admin", "operator"}
    return {
        "query_modes": svc is not None,
        "convert_to_deep": svc is not None,
        "retrieval_test": operator and svc is not None,
        **document_capabilities(svc, operator=operator),
    }
