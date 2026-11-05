"""Read-only retrieval diagnostics (plan R-01…R-03).

Runs the production channel dispatch, RRF and reranker for one question: no
planner, critic or generation, and never the retrieval cache, which only holds
fused results. Overrides apply to this test and never activate a service.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from agentic_graphrag.agent.fast_policy import fast_reranker
from agentic_graphrag.agent.retrieval_run import RetrievalSpec, run_retrieval
from agentic_graphrag.app.contracts import QueryRequest
from agentic_graphrag.app.query_exec import QueryExecution
from agentic_graphrag.app.query_visibility import query_scope
from agentic_graphrag.app.retrieval_runtime import run_diagnostic
from agentic_graphrag.app.tenant_context import tenant_entities
from agentic_graphrag.app.wiring import build_executor_for_service
from agentic_graphrag.config_query import FastRerankMode
from agentic_graphrag.core.evidence import Candidate
from agentic_graphrag.governance.budget import BudgetTracker
from agentic_graphrag.retrieval.snapshot import ALL_CHANNELS, ChannelRun, RetrievalSnapshot

if TYPE_CHECKING:
    from agentic_graphrag.app.query_service import QueryService

MAX_TOP_K = 100
MAX_ANCHORS = 4
MAX_RRF_K = 1000
PREVIEW_CHARS = 400


class RetrievalTestRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=2000)
    channels: list[str] = Field(default_factory=lambda: list(ALL_CHANNELS), min_length=1)
    top_k: int = Field(default=20, ge=1, le=MAX_TOP_K)
    final_k: int = Field(default=10, ge=1, le=MAX_TOP_K)
    rrf_k: int | None = Field(default=None, ge=1, le=MAX_RRF_K)
    rerank: FastRerankMode = FastRerankMode.CONFIGURED
    graph_anchors: list[str] = Field(default_factory=list, max_length=MAX_ANCHORS)
    timeout_ms: int | None = Field(default=None, ge=1, le=600_000)


def run_retrieval_test(
    svc: QueryService, req: RetrievalTestRequest, *, tenant_id: str, user_id: str = "anonymous"
) -> dict[str, Any]:
    query = QueryRequest(question=req.question, timeout_ms=req.timeout_ms)
    return run_diagnostic(
        svc,
        query,
        lambda execution, budget: _retrieve(svc, req, execution=execution, budget=budget),
        tenant_id=tenant_id,
        user_id=user_id,
    )


def _retrieve(
    svc: QueryService,
    req: RetrievalTestRequest,
    *,
    execution: QueryExecution,
    budget: BudgetTracker,
) -> dict[str, Any]:
    tenant_id = execution.tenant_id
    budget.check_deadline()
    executor = build_executor_for_service(
        bundle=svc.bundle,
        cfg=svc.cfg,
        settings=svc.settings,
        allow_llm=svc.allow_llm,
        known_entities=tenant_entities(svc, tenant_id),
        tenant_id=tenant_id or None,
        retrieval_cache=None,
        enable_cache=False,
        budget=budget,
    )
    # Hash embeddings support deterministic fixtures, not semantic diagnostics.
    # Match the document index projection's effective embedder availability.
    if not (svc.allow_llm and svc.settings.llm_api_key):
        executor.vector = None
    reranker, kind = fast_reranker(executor, req.rerank)
    spec = RetrievalSpec(
        query=req.question,
        channels=tuple(dict.fromkeys(req.channels)),
        top_k=req.top_k,
        final_k=req.final_k,
        rrf_k=req.rrf_k or executor.fusion_k,
        reranker=reranker,
        rerank_kind=kind,
        graph_anchors=tuple(req.graph_anchors),
    )
    snapshot = run_retrieval(
        executor, spec, tenant_id=tenant_id or None, visibility=query_scope(svc, execution).filter
    )
    return snapshot_payload(snapshot, index_version=_index_version(svc))


def _index_version(svc: QueryService) -> int | None:
    cache = svc.retrieval_cache
    return cache.index_version.current() if cache is not None else None


def snapshot_payload(snapshot: RetrievalSnapshot, *, index_version: int | None) -> dict[str, Any]:
    """Stage-by-stage view with one-based ranks and each stage's own scores."""
    fused_ranks = {c.id: rank for rank, c in enumerate(snapshot.fused, 1)}
    return {
        "query": snapshot.query,
        "channels": [_channel(run) for run in snapshot.channels],
        "rrf": [_rrf_row(c, rank) for rank, c in enumerate(snapshot.fused, 1)],
        "rerank": {
            **snapshot.rerank.model_dump(mode="json"),
            "results": [
                _rerank_row(c, rank, fused_ranks.get(c.id))
                for rank, c in enumerate(snapshot.reranked, 1)
            ],
        },
        "final_ids": [c.id for c in snapshot.final],
        "config": snapshot.config,
        "index_version": index_version,
        "cache_state": snapshot.cache_state,
        "hidden_by_visibility": snapshot.hidden_by_visibility,
        "unavailable_channels": snapshot.unavailable_channels(),
    }


def _identity(candidate: Candidate) -> dict[str, Any]:
    citation = next((c for c in candidate.citations if c.doc_id and c.chunk_id), None)
    return {
        "id": candidate.id,
        "type": candidate.type,
        "doc_id": citation.doc_id if citation else None,
        "chunk_id": citation.chunk_id if citation else None,
        "doc_version": citation.doc_version if citation else None,
        "chunk_revision": citation.chunk_revision if citation else None,
        "canonical_passage_id": citation.canonical_passage_id if citation else None,
        "breadcrumb": candidate.metadata.get("breadcrumb") or [],
        "preview": (candidate.content or "")[:PREVIEW_CHARS],
    }


def _channel(run: ChannelRun) -> dict[str, Any]:
    return {
        "channel": run.channel,
        "status": run.status,
        "error": run.error,
        "duration_ms": run.duration_ms,
        "hits": [
            {**_identity(hit), "rank": rank, "score": hit.score}
            for rank, hit in enumerate(run.hits, 1)
        ],
    }


def _rrf_row(candidate: Candidate, rank: int) -> dict[str, Any]:
    origins = candidate.structured.get("origins") or []
    return {
        **_identity(candidate),
        "rank": rank,
        "rrf_score": candidate.score,
        "contributions": [
            {
                "channel": str(origin.get("channel")),
                "rank": int(origin.get("rank", 0)) + 1,
                "score": origin.get("score"),
            }
            for origin in origins
        ],
    }


def _rerank_row(candidate: Candidate, rank: int, input_rank: int | None) -> dict[str, Any]:
    score = candidate.metadata.get("rerank_score")
    return {
        **_identity(candidate),
        "rank": rank,
        "input_rank": input_rank,
        "rerank_score": float(score) if score is not None else None,
    }
