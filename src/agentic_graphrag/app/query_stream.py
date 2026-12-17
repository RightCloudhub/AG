"""Live SSE query streaming (true incremental hops — P3-PERF-06)."""

from __future__ import annotations

import typing
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from agentic_graphrag.agent.guardrails import GuardrailConfig
from agentic_graphrag.agent.loop_stream import (
    EVENT_FINAL_CHAIN,
    AgentStreamEmptyError,
    iter_query_progress,
)
from agentic_graphrag.agent.options import QueryOptions
from agentic_graphrag.app.answer_cache import replay_cached_chain
from agentic_graphrag.app.contracts import QueryRequest
from agentic_graphrag.app.degradation_policy import (
    DEGRADED_CHANNELS_KEY,
    LOW_CONFIDENCE_KEY,
    apply_degradation_policy,
)
from agentic_graphrag.app.errors import INTERNAL_ERROR, ApiError
from agentic_graphrag.app.global_query import global_progress, uses_global
from agentic_graphrag.app.query_accounting import close_client
from agentic_graphrag.app.query_admission import _budget_api_error, _reserve
from agentic_graphrag.app.query_agent import timeout_error
from agentic_graphrag.app.query_dependencies import query_dependencies
from agentic_graphrag.app.query_exec import (
    QueryExecution,
    bind_deadline,
    guard_and_budget,
    query_options,
)
from agentic_graphrag.app.query_run import (
    _finalize_chain,
    _persist_and_commit,
    direct_events_for,
)
from agentic_graphrag.app.query_settlement import BudgetSettlement
from agentic_graphrag.app.query_visibility import query_scope
from agentic_graphrag.app.stream_events import (
    EVENT_ANSWER,
    EVENT_CACHE_HIT,
    EVENT_DEGRADED,
    EVENT_ERROR,
    EVENT_THINKING,
)
from agentic_graphrag.app.telemetry import record_failure as _record_failure
from agentic_graphrag.app.telemetry import record_metrics as _record_metrics
from agentic_graphrag.app.wiring import build_llm_for_service
from agentic_graphrag.core.evidence_scope import evidence_scope
from agentic_graphrag.core.reasoning import ReasoningChain
from agentic_graphrag.governance.budget import BudgetExceeded, DeadlineExceeded
from agentic_graphrag.governance.execution import (
    ExecutionStopped,
    current_execution,
    execution_scope,
)
from agentic_graphrag.observability.context import iterate_with_context, query_context
from agentic_graphrag.observability.degradation import (
    REASON_UNEXPECTED,
    ChannelStatus,
    record_degradation,
)
from agentic_graphrag.observability.logging_setup import request_id_var
from agentic_graphrag.observability.trace import TraceContext, get_tracer, span

if TYPE_CHECKING:
    from agentic_graphrag.agent.executor import Executor
    from agentic_graphrag.app.query_service import QueryService
    from agentic_graphrag.core.ports.llm import LLMClient

STAGE_ACCEPTED = "accepted"
ACCEPTED_TEXT = "已接收问题，正在分析"
Events = Iterator[tuple[str, dict[str, Any]]]


def stream_query_events(
    svc: QueryService, req: QueryRequest, *, tenant_id: str, user_id: str
) -> Events:
    """Yield SSE (event, payload) pairs with live hop progress."""
    from agentic_graphrag.app.query_entry import open_query_stream

    events, _deadline = open_query_stream(svc, req, tenant_id=tenant_id, user_id=user_id)
    return events


def stream_execution(
    svc: QueryService, execution: QueryExecution, *, progress_sent: bool = False
) -> Events:
    """First progress before any slow work (L-04), then cache or the live run."""
    if not progress_sent:
        execution.marks["first_progress_ms"] = execution.deadline.elapsed_ms()
        yield EVENT_THINKING, {"stage": STAGE_ACCEPTED, "text": ACCEPTED_TEXT}
    if direct_events_for(svc, execution) is None:
        try:
            chain = replay_cached_chain(svc, execution)
        except ApiError as exc:
            _record_failure(execution, exc)
            yield EVENT_ERROR, {"code": exc.code, "message": exc.message}
            return
        if chain is not None:
            payload = chain.model_dump(mode="json")
            yield EVENT_CACHE_HIT, {"query_id": chain.query_id}
            yield EVENT_ANSWER, payload
            return
    yield from iterate_with_context(_stream_live(svc, execution))


def _stream_live(svc: QueryService, execution: QueryExecution) -> Events:
    with execution_scope(reuse=True) as control:
        control.query_id = execution.query_id
        trace_ctx = get_tracer().start(
            query_id=execution.query_id, tenant_id=execution.tenant_id, user_id=execution.user_id
        )
        with (
            query_context(
                query_id=trace_ctx.query_id,
                tenant_id=execution.tenant_id,
                user_id=execution.user_id,
            ),
            evidence_scope(query_scope(svc, execution)),
        ):
            yield from _stream_with_budget(svc, execution, trace_ctx=trace_ctx)


def _stream_with_budget(
    svc: QueryService, execution: QueryExecution, *, trace_ctx: TraceContext
) -> Events:
    tenant_id, user_id = execution.tenant_id, execution.user_id
    settlement = BudgetSettlement(svc, tenant_id, user_id)
    guard_cfg, budget = _guard_and_budget(svc, execution.req)
    guard_cfg = bind_deadline(guard_cfg, budget, execution.deadline)
    if control := current_execution.get():
        control.budget = budget
        control.start_timeout(guard_cfg.query_timeout_seconds)
    answered = False
    try:
        _reserve(settlement)
        for etype, payload in _stream_agent(
            svc, execution, (guard_cfg, budget), settlement=settlement, trace_ctx=trace_ctx
        ):
            if etype == EVENT_ANSWER or payload.pop("_settled", False):
                answered = True
            yield etype, payload
    except Exception as exc:  # noqa: BLE001
        _record_failure(execution, exc)
        yield EVENT_ERROR, _stream_error_payload(exc, execution, guard_cfg)
    finally:
        if not answered:
            settlement.settle(budget)
        if control := current_execution.get():
            close_client(control)


def _stream_error_payload(
    exc: Exception, execution: QueryExecution, guard_cfg: GuardrailConfig
) -> dict[str, Any]:
    if isinstance(exc, ApiError):
        return {"code": exc.code, "message": exc.message}
    if isinstance(exc, ExecutionStopped):
        return {"code": "QUERY_CANCELLED", "message": str(exc)}
    if isinstance(exc, DeadlineExceeded):
        err = timeout_error(float(guard_cfg.query_timeout_seconds or 0))
        return {"code": err.code, "message": err.message}
    if isinstance(exc, BudgetExceeded):
        err = _budget_api_error(exc, tenant_id=execution.tenant_id, user_id=execution.user_id)
        return {"code": err.code, "message": err.message}
    if not isinstance(exc, AgentStreamEmptyError):
        record_degradation("query_stream", REASON_UNEXPECTED, exc, severity=ChannelStatus.FAILED)
    return {"code": INTERNAL_ERROR, "message": type(exc).__name__}


def _stream_agent(
    svc: QueryService,
    execution: QueryExecution,
    guard_budget: tuple[GuardrailConfig, Any],
    *,
    settlement: BudgetSettlement,
    trace_ctx: TraceContext,
) -> Events:
    """Build deps and stream agent progress without holding a process-global lock."""
    direct = direct_events_for(svc, execution)
    if direct is not None:
        yield from _consume_events(svc, execution, iter(direct), settlement=settlement, health=None)
        return
    executor, llm, opts = _build_stream_deps(svc, execution, guard_budget)
    req = execution.req
    with span(trace_ctx, "stream_query", question_chars=len(req.question)):
        if uses_global(svc, req):
            assert llm is not None and opts.budget is not None and opts.query_id is not None
            events = global_progress(svc, req, llm=llm, budget=opts.budget, query_id=opts.query_id)
        else:
            events = iter_query_progress(
                req.question, executor, llm if svc.allow_llm else None, options=opts
            )
        yield from _consume_events(svc, execution, events, settlement=settlement, health=executor)


def _guard_and_budget(svc: QueryService, req: QueryRequest) -> tuple[GuardrailConfig, Any]:
    return guard_and_budget(svc, req)


def _build_stream_deps(
    svc: QueryService,
    execution: QueryExecution,
    guard_budget: tuple[GuardrailConfig, Any],
) -> tuple[Executor, LLMClient | None, QueryOptions]:
    guard_cfg, budget = guard_budget
    tenant_id = execution.tenant_id
    budget.check_deadline()
    llm = build_llm_for_service(
        allow_llm=svc.allow_llm,
        settings=svc.settings,
        cfg=svc.cfg,
        budget=budget,
        tenant_id=tenant_id,
        kb_id=execution.req.kb_id,
    )
    if control := current_execution.get():
        control.llm = llm
    executor, llm = query_dependencies(svc, budget, tenant_id=tenant_id, llm=llm)
    budget.check_deadline()
    opts = query_options(svc, execution, executor=executor, guard_cfg=guard_cfg, budget=budget)
    return executor, llm, opts


def _consume_events(
    svc: QueryService,
    execution: QueryExecution,
    events: Iterator[tuple[str, object]],
    *,
    settlement: BudgetSettlement,
    health: Executor | None,
) -> Events:
    for etype, payload in events:
        if etype != EVENT_FINAL_CHAIN:
            yield etype, typing.cast(dict[str, object], payload)
            continue
        chain = _final_chain(payload)
        if health is not None:
            apply_degradation_policy(chain, health.health, svc.cfg)
        yield from _degraded_events(chain)
        yield from _finish_answer(svc, execution, chain, settlement=settlement)


def _final_chain(payload: Any) -> ReasoningChain:
    if isinstance(payload, ReasoningChain):
        return payload
    return ReasoningChain.model_validate(payload)


def _degraded_events(chain: ReasoningChain) -> Events:
    """Emit one ``degraded`` frame when the run lost a retrieval channel."""
    channels = chain.metadata.get(DEGRADED_CHANNELS_KEY) or []
    if not channels:
        return
    yield (
        EVENT_DEGRADED,
        {
            "channels": channels,
            "low_confidence": bool(chain.metadata.get(LOW_CONFIDENCE_KEY)),
        },
    )


def _finish_answer(
    svc: QueryService,
    execution: QueryExecution,
    chain: ReasoningChain,
    *,
    settlement: BudgetSettlement,
) -> Events:
    req, tenant_id, user_id = execution.req, execution.tenant_id, execution.user_id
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
    if req.audit_required and chain.metadata.get("audit_status") != "persisted":
        yield (
            EVENT_ERROR,
            {
                "code": "AUDIT_UNAVAILABLE",
                "message": "Durable audit could not be recorded",
                "query_id": chain.query_id,
                "_settled": True,
            },
        )
        return
    yield EVENT_ANSWER, chain.model_dump(mode="json")
