"""Query execution and streaming helpers for QueryService."""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING, Any, cast

from agentic_graphrag.agent.loop_stream_events import EVENT_FINAL_CHAIN
from agentic_graphrag.agent.options import QueryOptions
from agentic_graphrag.agent.pipeline import direct_events
from agentic_graphrag.agent.pipeline_tiers import stamp_execution
from agentic_graphrag.app.answer_cache import (  # noqa: F401
    _is_cacheable_answer,
    _maybe_cache_answer,
    _try_answer_cache,
)
from agentic_graphrag.app.contracts import QueryRequest, QueryResultData
from agentic_graphrag.app.degradation_policy import apply_degradation_policy
from agentic_graphrag.app.model_metadata import attach_model_metadata
from agentic_graphrag.app.query_accounting import close_client
from agentic_graphrag.app.query_admission import _budget_api_error, _reserve
from agentic_graphrag.app.query_agent import QUESTION_SPAN_PREVIEW, run_agent
from agentic_graphrag.app.query_boundary import check_active, run_bounded
from agentic_graphrag.app.query_dependencies import query_dependencies as build_query_deps
from agentic_graphrag.app.query_exec import (
    QueryExecution,
    bind_deadline,
    guard_and_budget,
    query_options,
    start_execution,
)
from agentic_graphrag.app.query_persistence import persist_chain, require_audit
from agentic_graphrag.app.query_settlement import (
    RESERVE_CALLS,
    RESERVE_COST,
    RESERVE_TOKENS,
    BudgetSettlement,
)
from agentic_graphrag.app.query_visibility import enforce_release, query_scope
from agentic_graphrag.app.telemetry import record_failure as _record_failure
from agentic_graphrag.app.telemetry import record_metrics as _record_metrics
from agentic_graphrag.app.wiring import _chain_to_data, build_llm_for_service
from agentic_graphrag.core.constants import MILLISECONDS_PER_SECOND
from agentic_graphrag.core.evidence_scope import evidence_scope
from agentic_graphrag.core.reasoning import ReasoningChain
from agentic_graphrag.governance.execution import current_execution, execution_scope
from agentic_graphrag.observability.context import query_context
from agentic_graphrag.observability.logging_setup import query_id_var, request_id_var
from agentic_graphrag.observability.trace import get_tracer

if TYPE_CHECKING:
    from agentic_graphrag.app.query_service import QueryService

MS_PER_SECOND = MILLISECONDS_PER_SECOND
__all__ = [
    "build_query_deps",
    "MS_PER_SECOND",
    "QUESTION_SPAN_PREVIEW",
    "RESERVE_CALLS",
    "RESERVE_COST",
    "RESERVE_TOKENS",
    "direct_events_for",
    "execute_query_chain",
    "execute_run_query",
    "run_execution",
    "stream_query_events",
    "_release_budget",
    "_reserve_budget",
]


def execute_run_query(
    svc: QueryService, req: QueryRequest, *, tenant_id: str, user_id: str
) -> QueryResultData:
    """Run a full query with cache, budget, audit, and metrics."""
    execution = start_execution(svc, req, tenant_id=tenant_id, user_id=user_id)
    if direct_events_for(svc, execution) is None:
        cached = _try_answer_cache(svc, execution)
        if cached is not None:
            return cached
    return _chain_to_data(run_execution(svc, execution))


def execute_query_chain(
    svc: QueryService, req: QueryRequest, *, tenant_id: str, user_id: str
) -> ReasoningChain:
    """Production query path minus the answer-cache *read*."""
    return run_bounded(
        svc,
        req,
        lambda: run_execution(svc, start_execution(svc, req, tenant_id=tenant_id, user_id=user_id)),
    )


def run_execution(svc: QueryService, execution: QueryExecution) -> ReasoningChain:
    tenant_id, user_id = execution.tenant_id, execution.user_id
    with (
        execution_scope() as control,
        query_context(query_id=execution.query_id, tenant_id=tenant_id, user_id=user_id),
        evidence_scope(query_scope(svc, execution)),
    ):
        control.query_id = execution.query_id
        return _execute_query_chain(svc, execution)


def direct_events_for(
    svc: QueryService, execution: QueryExecution
) -> list[tuple[str, object]] | None:
    if execution.req.strategy == "global":
        return None
    return direct_events(
        execution.req.question,
        options=QueryOptions(
            query_id=execution.query_id,
            allow_llm=svc.allow_llm,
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
        if control := current_execution.get():
            control.budget = budget
            control.start_timeout(guard_cfg.query_timeout_seconds)
        direct = direct_events_for(svc, execution)
        chain = (
            cast(ReasoningChain, dict(direct)[EVENT_FINAL_CHAIN])
            if direct is not None
            else _invoke_agent(
                svc,
                req,
                tenant_id=tenant_id,
                user_id=user_id,
                execution=execution,
                guard_budget=(guard_cfg, budget),
            )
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
        require_audit(req, chain)
        return chain
    except BaseException as exc:
        if not settlement.deferred:
            settlement.settle(budget)
        if isinstance(exc, Exception):
            _record_failure(execution, exc)
        raise
    finally:
        if control := current_execution.get():
            close_client(control)


def _reserve_budget(svc: QueryService, *, tenant_id: str, user_id: str) -> None:
    _reserve(BudgetSettlement(svc, tenant_id, user_id))


def _release_budget(svc: QueryService, *, tenant_id: str, user_id: str) -> None:
    if svc.multi_budget:
        svc.multi_budget.release(
            tenant_id=tenant_id,
            user_id=user_id,
            reserved_calls=RESERVE_CALLS,
            reserved_tokens=RESERVE_TOKENS,
            reserved_cost=RESERVE_COST,
        )


def stream_query_events(
    svc: QueryService, req: QueryRequest, *, tenant_id: str, user_id: str
) -> Iterator[tuple[str, dict[str, Any]]]:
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
        query_id=query_id_var.get() or run.query_id, tenant_id=tenant_id, user_id=user_id
    )
    budget.check_deadline()
    llm = build_llm_for_service(
        allow_llm=svc.allow_llm,
        settings=svc.settings,
        cfg=svc.cfg,
        budget=budget,
        tenant_id=tenant_id,
        kb_id=req.kb_id,
    )
    if control := current_execution.get():
        control.llm = llm
    executor, llm = build_query_deps(svc, budget, tenant_id=tenant_id, llm=llm)
    budget.check_deadline()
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
        "kb_id": req.kb_id,
        "strategy": chain.metadata.get("strategy", "local"),
        "requested_strategy": req.strategy,
        "doc_ids": req.doc_ids,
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
    attach_model_metadata(svc, chain)
    persist_chain(svc, chain)
    if svc.enable_cache and svc.retrieval_cache is not None and execution.cache_readable:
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
    if control := current_execution.get():
        control.settled = True
