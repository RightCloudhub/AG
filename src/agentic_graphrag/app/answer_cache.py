"""Answer-cache read/write for the query use case (tenant/user scoped)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agentic_graphrag.agent.pipeline_tiers import stamp_execution
from agentic_graphrag.app.contracts import QueryRequest, QueryResultData
from agentic_graphrag.app.evidence_sources import catalog_visible
from agentic_graphrag.app.query_boundary import check_active
from agentic_graphrag.app.query_persistence import persist_chain, require_audit
from agentic_graphrag.app.query_visibility import chain_is_current
from agentic_graphrag.app.telemetry import record_metrics
from agentic_graphrag.core.reasoning import CostStats, QueryStatus, ReasoningChain
from agentic_graphrag.observability.degradation import (
    DEGRADED_CHANNELS_KEY,
    LOW_CONFIDENCE_KEY,
    REASON_CACHE_WRITE_FAILED,
    record_degradation,
)
from agentic_graphrag.observability.logging_setup import request_id_var

if TYPE_CHECKING:
    from agentic_graphrag.app.query_exec import QueryExecution
    from agentic_graphrag.app.query_service import QueryService


def replay_cached_chain(svc: QueryService, execution: QueryExecution) -> ReasoningChain | None:
    """Read the answer cache and re-issue a hit under this request's identity (C-02).

    A hit gets a fresh query ID, current caller metadata and this request's
    time and (zero) cost; the origin is recorded separately, and the historical
    usage is never reported as new spend. It is audited so feedback and
    Convert-to-Deep can reference the ID the caller actually received.
    """
    if not (svc.enable_cache and svc.retrieval_cache and execution.cache_readable):
        return None
    req, tenant_id = execution.req, execution.tenant_id
    hit = svc.retrieval_cache.get_answer(
        req.question,
        tenant_id=tenant_id,
        user_id=execution.user_id,
        max_hops=req.max_hops,
        force_agentic=req.force_agentic,
        timeout_ms=req.timeout_ms,
        policy=execution.policy.cache_key(),
        index_token=execution.index_generation,
    )
    if hit is None:
        return None
    check_active(execution.deadline)
    meta = hit.get("metadata") if isinstance(hit, dict) else None
    if isinstance(meta, dict) and meta.get("tenant_id") not in (None, tenant_id):
        return None
    cached = ReasoningChain.model_validate(hit)
    if not _valid_cached_chain(svc, execution, cached):
        return None
    chain = _reissue(cached, execution)
    persist_chain(svc, chain)
    require_audit(req, chain)
    record_metrics(chain, tenant_id=tenant_id, user_id=execution.user_id)
    return chain


def _valid_cached_chain(
    svc: QueryService, execution: QueryExecution, cached: ReasoningChain
) -> bool:
    req, tenant_id = execution.req, execution.tenant_id
    meta = cached.metadata or {}
    if meta.get("tenant_id", "default") != tenant_id or meta.get("kb_id", "default") != req.kb_id:
        return False
    if meta.get("requested_strategy", "auto") != req.strategy:
        return False
    if not chain_is_current(svc, execution, cached):
        return False
    if not catalog_visible(svc, meta.get("evidence", []), current=True):
        return False
    return (
        svc.audit_store is None
        or svc.audit_store.get_for_tenant(cached.query_id, tenant_id) is not None
    )


def _reissue(cached: ReasoningChain, execution: QueryExecution) -> ReasoningChain:
    origin_id = cached.query_id
    chain = cached.model_copy(update={"query_id": execution.query_id, "cost": CostStats()})
    chain.cost.latency_ms = execution.deadline.elapsed_ms()
    chain.metadata = {
        **(cached.metadata or {}),
        "cache_hit": True,
        "original_query_id": origin_id,
        "tenant_id": execution.tenant_id,
        "user_id": execution.user_id,
        "query_id": execution.query_id,
        "request_id": request_id_var.get(),
    }
    return stamp_execution(
        chain,
        requested_mode=execution.policy.requested_mode,
        policy_version=execution.policy.policy_version,
        total_ms=chain.cost.latency_ms,
        cache="hit",
        cached_query_id=origin_id,
    )


def cached_chain(
    svc: QueryService, req: QueryRequest, *, tenant_id: str, user_id: str
) -> ReasoningChain | None:
    """Compatibility helper used by StreamBridge tests to read/reissue one cached chain."""
    from agentic_graphrag.app.query_exec import start_execution
    from agentic_graphrag.governance.execution import current_execution

    ctrl = current_execution.get()
    execution = start_execution(
        svc, req, tenant_id=tenant_id, user_id=user_id, query_id=ctrl.query_id if ctrl else None
    )
    chain = replay_cached_chain(svc, execution)
    if chain is not None or not (
        svc.enable_cache and svc.retrieval_cache and execution.cache_readable
    ):
        return chain
    # Fallback for tests that seed RetrievalCache.set_answer() directly with default policy="".
    hit = svc.retrieval_cache.get_answer(
        req.question,
        tenant_id=tenant_id,
        user_id=user_id,
        max_hops=req.max_hops,
        force_agentic=req.force_agentic,
        timeout_ms=req.timeout_ms,
        index_token=execution.index_generation,
    )
    if hit is None:
        return None
    cached = ReasoningChain.model_validate(hit)
    if not _valid_cached_chain(svc, execution, cached):
        return None
    reissued = _reissue(cached, execution)
    persist_chain(svc, reissued)
    require_audit(req, reissued)
    record_metrics(reissued, tenant_id=tenant_id, user_id=user_id)
    return reissued


def _try_answer_cache(svc: QueryService, execution: QueryExecution) -> QueryResultData | None:
    from agentic_graphrag.app.wiring import _chain_to_data

    chain = replay_cached_chain(svc, execution)
    return _chain_to_data(chain) if chain is not None else None


def _is_cacheable_answer(chain: ReasoningChain) -> bool:
    """Only fully answered, non-degraded results may enter the answer cache."""
    if chain.status != QueryStatus.ANSWERED:
        return False
    if not (chain.answer or "").strip():
        return False
    meta = chain.metadata or {}
    # Even a single degraded channel can leave incomplete evidence or fallback
    # text that must be recomputed after recovery, regardless of low_confidence.
    if (
        meta.get("llm_degraded")
        or meta.get("rerank_degraded")
        or meta.get(LOW_CONFIDENCE_KEY)
        or meta.get(DEGRADED_CHANNELS_KEY)
    ):
        return False
    return True


def _maybe_cache_answer(
    svc: QueryService,
    req: QueryRequest,
    chain: ReasoningChain,
    *,
    tenant_id: str,
    user_id: str,
    policy: str = "",
    index_token: str | None = None,
) -> None:
    """Cache successful answers only (skip no/partial/degraded answers)."""
    if not _is_cacheable_answer(chain):
        return
    assert svc.retrieval_cache is not None
    payload = chain.model_dump(mode="json")
    try:
        svc.retrieval_cache.set_answer(
            req.question,
            payload,
            tenant_id=tenant_id,
            user_id=user_id,
            max_hops=req.max_hops,
            force_agentic=req.force_agentic,
            timeout_ms=req.timeout_ms,
            policy=policy,
            index_token=index_token,
        )
    except Exception as exc:
        # Losing the cache write only costs the next identical query.
        record_degradation("answer_cache", REASON_CACHE_WRITE_FAILED, exc)
