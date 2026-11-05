"""Query execution and streaming helpers for QueryService."""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING, Any, cast

from agentic_graphrag.agent.loop_stream_events import EVENT_FINAL_CHAIN
from agentic_graphrag.agent.options import QueryOptions
from agentic_graphrag.agent.pipeline import direct_events
from agentic_graphrag.agent.pipeline_tiers import stamp_execution
from agentic_graphrag.app.answer_cache import (  # noqa: F401 — re-exported
    _is_cacheable_answer,
    _maybe_cache_answer,
    _try_answer_cache,
)
from agentic_graphrag.app.contracts import QueryRequest, QueryResultData
from agentic_graphrag.app.degradation_policy import apply_degradation_policy
from agentic_graphrag.app.query_admission import _budget_api_error, _reserve
from agentic_graphrag.app.query_agent import QUESTION_SPAN_PREVIEW, run_agent
from agentic_graphrag.app.query_boundary import check_active, run_bounded
from agentic_graphrag.app.query_exec import (
    QueryExecution,
    bind_deadline,
    guard_and_budget,
    query_options,
    start_execution,
)
from agentic_graphrag.app.query_settlement import BudgetSettlement
from agentic_graphrag.app.query_visibility import enforce_release, query_scope
from agentic_graphrag.app.telemetry import record_failure as _record_failure
from agentic_graphrag.app.telemetry import record_metrics as _record_metrics
from agentic_graphrag.app.telemetry import save_chain_audit
from agentic_graphrag.app.tenant_context import tenant_entities
from agentic_graphrag.app.wiring import (
    _chain_to_data,
    build_executor_for_service,
    build_llm_for_service,
)
from agentic_graphrag.core.constants import MILLISECONDS_PER_SECOND
from agentic_graphrag.core.evidence_scope import evidence_scope
from agentic_graphrag.core.reasoning import ReasoningChain
from agentic_graphrag.observability.context import query_context
from agentic_graphrag.observability.logging_setup import query_id_var, request_id_var
from agentic_graphrag.observability.trace import get_tracer

if TYPE_CHECKING:
    from agentic_graphrag.app.query_service import QueryService

MS_PER_SECOND = MILLISECONDS_PER_SECOND
# Re-export for service_stream / tests.
__all__ = [
    "MS_PER_SECOND",
    "QUESTION_SPAN_PREVIEW",
    "execute_query_chain",
    "execute_run_query",
    "stream_query_events",
]


def execute_run_query(
    svc: QueryService,
    req: QueryRequest,
    *,
    tenant_id: str,
    user_id: str,
) -> QueryResultData:
    """Run a full query with cache, budget, audit, and metrics."""
    execution = start_execution(svc, req, tenant_id=tenant_id, user_id=user_id)
    if direct_events_for(execution) is None:
        cached = _try_answer_cache(svc, execution)
        if cached is not None:
            return cached
    return _chain_to_data(run_execution(svc, execution))


def execute_query_chain(
    svc: QueryService,
    req: QueryRequest,
    *,
    tenant_id: str,
    user_id: str,
) -> ReasoningChain:
    """Production query path minus the answer-cache *read*: budget reservation,
    pipeline, finalize, audit, cache write, budget commit, metrics.

    Returns the full :class:`ReasoningChain` for drivers that need step-level
    detail (eval, CLI). The HTTP path is :func:`execute_run_query`.
    """
    return run_bounded(
        svc,
        req,
        lambda: run_execution(svc, start_execution(svc, req, tenant_id=tenant_id, user_id=user_id)),
    )


def run_execution(svc: QueryService, execution: QueryExecution) -> ReasoningChain:
    tenant_id, user_id = execution.tenant_id, execution.user_id
    with (
        query_context(query_id=execution.query_id, tenant_id=tenant_id, user_id=user_id),
        evidence_scope(query_scope(svc, execution)),
    ):
        return _execute_query_chain(svc, execution)


def direct_events_for(execution: QueryExecution) -> list[tuple[str, object]] | None:
    return direct_events(
        execution.req.question,
        options=QueryOptions(
            query_id=execution.query_id,
            requested_mode=execution.policy.requested_mode,
            fast_preference=execution.policy.fast_preference,
        ),
    )


def _execute_query_chain(svc: QueryService, execution: QueryExecution) -> ReasoningChain:
    check_active(execution.deadline)
    req, tenant_id, user_id = execution.req, execution.tenant_id, execution.user_id
    settlement = BudgetSettlement(svc, tenant_id, user_id)
    _reserve(settlement)
    budget: Any = None
    try:
        guard_cfg, budget = guard_and_budget(svc, req)
        guard_cfg = bind_deadline(guard_cfg, budget, execution.deadline)
        direct = direct_events_for(execution)
        if direct is not None:
            chain = cast(ReasoningChain, dict(direct)[EVENT_FINAL_CHAIN])
        else:
            chain = _invoke_agent(
                svc,
                req,
                tenant_id=tenant_id,
                user_id=user_id,
                execution=execution,
                guard_budget=(guard_cfg, budget),
            )
        _finalize_chain(
            chain,
            execution=execution,
            req=req,
            tenant_id=tenant_id,
            user_id=user_id,
            request_id=request_id_var.get(),
        )
        _persist_and_commit(svc, req, chain, execution=execution, settlement=settlement)
        _record_metrics(chain, tenant_id=tenant_id, user_id=user_id)
        return chain
    except Exception as exc:
        if not settlement.deferred:
            settlement.settle(budget)
        _record_failure(execution, exc)
        raise


def stream_query_events(
    svc: QueryService,
    req: QueryRequest,
    *,
    tenant_id: str,
    user_id: str,
) -> Iterator[tuple[str, dict[str, Any]]]:
    """Yield SSE (event, payload) with live hop progress (P3-PERF-06).

    Implementation lives in :mod:`agentic_graphrag.app.query_stream` so this
    module stays under the code-metrics file-size budget.
    """
    from agentic_graphrag.app.query_stream import stream_query_events as _live

    yield from _live(svc, req, tenant_id=tenant_id, user_id=user_id)


def _invoke_agent(
    svc: QueryService,
    req: QueryRequest,
    *,
    tenant_id: str,
    user_id: str,
    execution: QueryExecution | None = None,
    guard_budget: tuple[Any, Any] | None = None,
) -> ReasoningChain:
    run = execution or start_execution(svc, req, tenant_id=tenant_id, user_id=user_id)
    guard_cfg, budget = guard_budget or guard_and_budget(svc, req)
    trace_ctx = get_tracer().start(
        query_id=query_id_var.get() or None, tenant_id=tenant_id, user_id=user_id
    )
    # Build deps without a process-global lock so concurrent queries can proceed.
    known_entities = tenant_entities(svc, tenant_id)
    budget.check_deadline()
    executor = build_executor_for_service(
        bundle=svc.bundle,
        cfg=svc.cfg,
        settings=svc.settings,
        allow_llm=svc.allow_llm,
        known_entities=known_entities,
        tenant_id=tenant_id or None,
        retrieval_cache=svc.retrieval_cache,
        enable_cache=svc.enable_cache,
        budget=budget,
    )
    budget.check_deadline()
    llm = build_llm_for_service(
        allow_llm=svc.allow_llm, settings=svc.settings, cfg=svc.cfg, budget=budget
    )
    chain = run_agent(
        svc,
        req,
        executor=executor,
        llm=llm,
        guard_cfg=guard_cfg,
        budget=budget,
        trace_ctx=trace_ctx,
        budget_error_factory=lambda exc: _budget_api_error(
            exc, tenant_id=tenant_id, user_id=user_id
        ),
        tenant_id=tenant_id,
        options=query_options(svc, run, executor=executor, guard_cfg=guard_cfg, budget=budget),
    )
    # O-9: a run that lost retrieval channels must say so in its response.
    apply_degradation_policy(chain, executor.health, svc.cfg)
    get_tracer().rekey(trace_ctx.query_id, chain.query_id)
    return chain


def _finalize_chain(
    chain: ReasoningChain,
    *,
    execution: QueryExecution,
    req: QueryRequest,
    tenant_id: str,
    user_id: str,
    request_id: str = "",
) -> None:
    if req.force_agentic:
        chain.metadata = {**(chain.metadata or {}), "force_agentic": True}
    chain.cost.latency_ms = execution.deadline.elapsed_ms()
    chain.metadata = {
        **(chain.metadata or {}),
        "tenant_id": tenant_id,
        "user_id": user_id,
        "query_id": chain.query_id,
        "request_id": request_id,
    }
    if execution.conversion is not None:
        chain.metadata["conversion"] = execution.conversion
    stamp_execution(
        chain,
        requested_mode=execution.policy.requested_mode,
        policy_version=execution.policy.policy_version,
        total_ms=chain.cost.latency_ms,
        cache="miss",
        index_generation=execution.index_generation,
        **execution.marks,
    )


def _persist_and_commit(
    svc: QueryService,
    req: QueryRequest,
    chain: ReasoningChain,
    *,
    execution: QueryExecution,
    settlement: BudgetSettlement,
) -> None:
    check_active(execution.deadline)
    enforce_release(svc, execution, chain)
    check_active(execution.deadline)
    save_chain_audit(svc.audit_store, chain)
    if svc.enable_cache and svc.retrieval_cache is not None:
        _maybe_cache_answer(
            svc,
            req,
            chain,
            tenant_id=execution.tenant_id,
            user_id=execution.user_id,
            policy=execution.policy.cache_key(),
            index_token=execution.index_generation,
        )
    settlement.settle_usage(llm_calls=chain.cost.llm_calls, tokens=chain.cost.tokens)
