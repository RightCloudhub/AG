"""Bounded, metered execution of a retrieval-only diagnostic."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

from agentic_graphrag.app.contracts import QueryRequest
from agentic_graphrag.app.query_admission import _budget_api_error, _reserve
from agentic_graphrag.app.query_agent import timeout_error
from agentic_graphrag.app.query_exec import (
    QueryExecution,
    current_generation,
    guard_and_budget,
    start_execution,
)
from agentic_graphrag.app.query_settlement import BudgetSettlement
from agentic_graphrag.app.query_visibility import query_scope
from agentic_graphrag.core.deadline import CANCEL_TIMEOUT
from agentic_graphrag.core.evidence_scope import evidence_scope
from agentic_graphrag.governance.budget import BudgetExceeded, BudgetTracker, DeadlineExceeded
from agentic_graphrag.observability.context import query_context, submit_with_context

if TYPE_CHECKING:
    from agentic_graphrag.app.query_service import QueryService

_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="agr-retrieval-test")
Work = Callable[[QueryExecution, BudgetTracker], dict[str, Any]]


def run_diagnostic(
    svc: QueryService, req: QueryRequest, work: Work, *, tenant_id: str, user_id: str
) -> dict[str, Any]:
    execution = start_execution(svc, req, tenant_id=tenant_id, user_id=user_id)
    _, budget = guard_and_budget(svc, req)
    budget.deadline = execution.deadline
    settlement = BudgetSettlement(svc, tenant_id, user_id)
    _reserve(settlement)
    try:
        with (
            query_context(query_id=execution.query_id, tenant_id=tenant_id, user_id=user_id),
            evidence_scope(query_scope(svc, execution)),
        ):
            future = submit_with_context(_POOL, work, execution, budget)
        try:
            result = future.result(timeout=execution.deadline.remaining())
        except TimeoutError:
            execution.deadline.cancel(CANCEL_TIMEOUT)
            settlement.defer()
            future.add_done_callback(lambda _done: settlement.settle(budget))
            raise timeout_error(execution.deadline.total_seconds) from None
        budget.check_deadline()
        result.update(usage=budget.snapshot(), index_generation=execution.index_generation)
        result["stale"] = current_generation(svc, tenant_id) != execution.index_generation
        if result["stale"]:
            _hide_stale(result)
        return result
    except DeadlineExceeded:
        raise timeout_error(execution.deadline.total_seconds) from None
    except BudgetExceeded as exc:
        raise _budget_api_error(exc, tenant_id=tenant_id, user_id=user_id) from exc
    finally:
        if not settlement.deferred:
            settlement.settle(budget)


def _hide_stale(result: dict[str, Any]) -> None:
    for channel in result["channels"]:
        result["hidden_by_visibility"] += len(channel["hits"])
        channel["hits"] = []
    result["rrf"] = []
    result["rerank"]["results"] = []
    result["final_ids"] = []
