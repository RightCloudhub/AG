"""Agent invocation helpers for QueryService (keeps service_query under size budget)."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from typing import TYPE_CHECKING

from agentic_graphrag.agent.executor import Executor
from agentic_graphrag.agent.guardrails import GuardrailConfig
from agentic_graphrag.agent.loop import run_query as agent_run_query
from agentic_graphrag.agent.options import QueryOptions
from agentic_graphrag.app.contracts import QueryRequest
from agentic_graphrag.app.errors import INTERNAL_ERROR, SERVICE_UNAVAILABLE, ApiError
from agentic_graphrag.core.deadline import CANCEL_TIMEOUT
from agentic_graphrag.core.ports.llm import LLMClient
from agentic_graphrag.core.reasoning import ReasoningChain
from agentic_graphrag.governance.budget import BudgetExceeded, BudgetTracker, DeadlineExceeded
from agentic_graphrag.observability.context import query_context, submit_with_context
from agentic_graphrag.observability.trace import TraceContext, span

if TYPE_CHECKING:
    from agentic_graphrag.app.query_service import QueryService
    from agentic_graphrag.app.query_settlement import BudgetSettlement

QUESTION_SPAN_PREVIEW = 120
_AGENT_POOL = ThreadPoolExecutor(max_workers=32, thread_name_prefix="agr-query")

_TRANSPORT_TYPES = frozenset(
    {
        "ConnectTimeout",
        "ReadTimeout",
        "WriteTimeout",
        "PoolTimeout",
        "ConnectError",
        "TimeoutException",
        "RemoteProtocolError",
    }
)


def run_agent_with_timeout(
    svc: QueryService,
    req: QueryRequest,
    *,
    executor: Executor,
    llm: LLMClient | None,
    guard_cfg: GuardrailConfig,
    budget: BudgetTracker,
    trace_ctx: TraceContext,
    budget_error_factory: Callable[[BudgetExceeded], ApiError],
    tenant_id: str = "",
    options: QueryOptions | None = None,
    settlement: BudgetSettlement | None = None,
) -> ReasoningChain:
    """Hard wall-clock timeout around the agent (hop checks alone cannot cancel LLM I/O).

    On timeout the query is cancelled so the abandoned worker starts no new
    calls, and settlement waits for it: usage recorded after the 504 stays
    attributed to this query (plan L-06).
    """
    deadline = guard_cfg.deadline
    timeout_s = float(guard_cfg.query_timeout_seconds or 0)
    wait = deadline.remaining() if deadline is not None else (timeout_s or None)
    fut = submit_with_context(
        _AGENT_POOL,
        run_agent,
        svc,
        req,
        executor=executor,
        llm=llm,
        guard_cfg=guard_cfg,
        budget=budget,
        trace_ctx=trace_ctx,
        budget_error_factory=budget_error_factory,
        tenant_id=tenant_id,
        options=options,
    )
    try:
        return fut.result(timeout=wait)
    except FuturesTimeout as exc:
        if deadline is not None:
            deadline.cancel(CANCEL_TIMEOUT)
        if settlement is not None:
            settlement.defer()
            fut.add_done_callback(lambda _done: settlement.settle(budget))
        raise timeout_error(timeout_s) from exc


def timeout_error(timeout_s: float) -> ApiError:
    return ApiError(
        SERVICE_UNAVAILABLE,
        f"Query timed out after {timeout_s:g}s",
        status_code=504,
        details={"reason": "query_timeout", "timeout_seconds": timeout_s},
    )


def run_agent(
    svc: QueryService,
    req: QueryRequest,
    *,
    executor: Executor,
    llm: LLMClient | None,
    guard_cfg: GuardrailConfig,
    budget: BudgetTracker,
    trace_ctx: TraceContext,
    budget_error_factory: Callable[[BudgetExceeded], ApiError],
    tenant_id: str = "",
    options: QueryOptions | None = None,
) -> ReasoningChain:
    with query_context(query_id=trace_ctx.query_id, tenant_id=tenant_id, user_id=trace_ctx.user_id):
        try:
            with span(trace_ctx, "run_query", question=req.question[:QUESTION_SPAN_PREVIEW]):
                return agent_run_query(
                    req.question,
                    executor,
                    llm if svc.allow_llm else None,
                    options=options
                    or QueryOptions(
                        query_id=trace_ctx.query_id,
                        guard_cfg=guard_cfg,
                        budget=budget,
                        allow_llm=svc.allow_llm,
                        force_agentic=req.force_agentic,
                        enable_triage=svc.enable_triage and not req.force_agentic,
                        known_entities=executor.known_entities,
                        tenant_id=tenant_id,
                    ),
                )
        except DeadlineExceeded as exc:
            raise timeout_error(float(guard_cfg.query_timeout_seconds or 0)) from exc
        except BudgetExceeded as exc:
            raise budget_error_factory(exc) from exc
        except Exception as exc:  # noqa: BLE001 — map to safe envelope
            raise map_query_exception(exc) from exc


def map_query_exception(exc: BaseException) -> ApiError:
    """Prefer 503 for upstream LLM transport failures over opaque 500."""
    name = type(exc).__name__
    msg = str(exc).lower()
    transport = name in _TRANSPORT_TYPES or "timeout" in name.lower()
    if transport or "handshake operation timed out" in msg:
        return ApiError(
            SERVICE_UNAVAILABLE,
            "LLM upstream unavailable or timed out",
            status_code=503,
            details={"type": name},
        )
    if name == "RuntimeError" and "circuit open" in msg:
        return ApiError(
            SERVICE_UNAVAILABLE,
            "LLM circuit open",
            status_code=503,
            details={"type": name},
        )
    return ApiError(
        INTERNAL_ERROR,
        "Query failed",
        status_code=500,
        details={"type": name},
    )
