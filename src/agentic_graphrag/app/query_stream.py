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
from agentic_graphrag.app.query_admission import _budget_api_error, _reserve
from agentic_graphrag.app.query_agent import timeout_error
from agentic_graphrag.app.query_exec import (
    QueryExecution,
    bind_deadline,
    guard_and_budget,
    query_options,
)
from agentic_graphrag.app.query_run import (
    QUESTION_SPAN_PREVIEW,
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
from agentic_graphrag.app.tenant_context import tenant_entities
from agentic_graphrag.app.wiring import build_executor_for_service, build_llm_for_service
from agentic_graphrag.core.evidence_scope import evidence_scope
from agentic_graphrag.core.reasoning import ReasoningChain
from agentic_graphrag.governance.budget import BudgetExceeded, DeadlineExceeded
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
    svc: QueryService,
    req: QueryRequest,
    *,
    tenant_id: str,
    user_id: str,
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
    if direct_events_for(execution) is None:
        chain = replay_cached_chain(svc, execution)
        if chain is not None:
            payload = chain.model_dump(mode="json")
            yield EVENT_CACHE_HIT, {"query_id": chain.query_id}
            yield EVENT_ANSWER, payload
            return
    yield from iterate_with_context(_stream_live(svc, execution))


def _stream_live(svc: QueryService, execution: QueryExecution) -> Events:
    trace_ctx = get_tracer().start(
        query_id=execution.query_id, tenant_id=execution.tenant_id, user_id=execution.user_id
    )
    with (
        query_context(
            query_id=trace_ctx.query_id, tenant_id=execution.tenant_id, user_id=execution.user_id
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
    answered = False
    try:
        _reserve(settlement)
        for etype, payload in _stream_agent(
            svc, execution, (guard_cfg, budget), settlement=settlement, trace_ctx=trace_ctx
        ):
            answered = answered or etype == EVENT_ANSWER
            yield etype, payload
    except ApiError as exc:
        _record_failure(execution, exc)
        yield EVENT_ERROR, {"code": exc.code, "message": exc.message}
    except DeadlineExceeded as exc:
        _record_failure(execution, exc)
        err = timeout_error(float(guard_cfg.query_timeout_seconds or 0))
        yield EVENT_ERROR, {"code": err.code, "message": err.message}
    except BudgetExceeded as exc:
        _record_failure(execution, exc)
        err = _budget_api_error(exc, tenant_id=tenant_id, user_id=user_id)
        yield EVENT_ERROR, {"code": err.code, "message": err.message}
    except AgentStreamEmptyError as exc:
        _record_failure(execution, exc)
        yield EVENT_ERROR, {"code": INTERNAL_ERROR, "message": type(exc).__name__}
    except Exception as exc:  # noqa: BLE001
        # The client sees an error frame; before this the server saw nothing at all.
        record_degradation("query_stream", REASON_UNEXPECTED, exc, severity=ChannelStatus.FAILED)
        _record_failure(execution, exc)
        yield EVENT_ERROR, {"code": INTERNAL_ERROR, "message": type(exc).__name__}
    finally:
        # Closed early (disconnect/timeout) or failed: actual spend still settles, once.
        if not answered:
            settlement.settle(budget)


def _stream_agent(
    svc: QueryService,
    execution: QueryExecution,
    guard_budget: tuple[GuardrailConfig, Any],
    *,
    settlement: BudgetSettlement,
    trace_ctx: TraceContext,
) -> Events:
    """Build deps and stream agent progress without holding a process-global lock.

    Holding a lock across the full SSE lifetime blocked other queries when a
    slow client drained events slowly. Build is cheap and stores are shared.
    Direct answers never reach dependency setup (plan L-03).
    """
    direct = direct_events_for(execution)
    if direct is not None:
        yield from _consume_events(svc, execution, iter(direct), settlement=settlement, health=None)
        return
    executor, llm, opts = _build_stream_deps(svc, execution, guard_budget)
    req = execution.req
    with span(trace_ctx, "stream_query", question=req.question[:QUESTION_SPAN_PREVIEW]):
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
            # O-9: fold the run's channel health into the chain, then tell the client
            # which channels degraded before the answer arrives.
            apply_degradation_policy(chain, health.health, svc.cfg)
        yield from _degraded_events(chain)
        yield from _finish_answer(svc, execution, chain, settlement=settlement)


def _final_chain(payload: Any) -> ReasoningChain:
    if isinstance(payload, ReasoningChain):
        return payload
    return ReasoningChain.model_validate(payload)


def _degraded_events(chain: ReasoningChain) -> Iterator[tuple[str, dict[str, Any]]]:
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
    # Streamed audit records used to carry an empty request_id while the
    # non-streaming path set it (docs/design/BUSINESS_LOGIC.md BL-11).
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
    yield EVENT_ANSWER, chain.model_dump(mode="json")
