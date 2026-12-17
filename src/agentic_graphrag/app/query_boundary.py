"""Bound the entire query, including admission, cache and dependency setup.

The worker owns settlement until it exits. Cancelling the caller never releases
its reservation early or attributes a late provider response to another query.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from typing import TYPE_CHECKING

from agentic_graphrag.app.contracts import QueryRequest
from agentic_graphrag.app.query_agent import timeout_error
from agentic_graphrag.core.deadline import CANCEL_TIMEOUT, QueryDeadline, effective_timeout_seconds
from agentic_graphrag.observability.context import submit_with_context

if TYPE_CHECKING:
    from agentic_graphrag.app.query_service import QueryService

_DEADLINE: ContextVar[QueryDeadline | None] = ContextVar("query_wall_deadline", default=None)
_QUERY_POOL = ThreadPoolExecutor(max_workers=32, thread_name_prefix="agr-request")


def new_deadline(svc: QueryService, req: QueryRequest) -> QueryDeadline:
    return QueryDeadline.start(
        effective_timeout_seconds(req.timeout_ms, svc.cfg.guardrails.query_timeout_seconds),
        finalize_reserve_seconds=svc.cfg.query_tiers.finalize_reserve_ms / 1000,
    )


def active_deadline(svc: QueryService, req: QueryRequest) -> QueryDeadline:
    return _DEADLINE.get() or new_deadline(svc, req)


def check_active(deadline: QueryDeadline) -> None:
    if deadline.stop_reason():
        raise timeout_error(deadline.total_seconds)


def run_bounded[T](svc: QueryService, req: QueryRequest, call: Callable[[], T]) -> T:
    if _DEADLINE.get() is not None:
        return call()
    deadline = new_deadline(svc, req)
    future = submit_with_context(_QUERY_POOL, _run, deadline, call)
    try:
        return future.result(timeout=deadline.remaining())
    except TimeoutError as exc:
        deadline.cancel(CANCEL_TIMEOUT)
        future.cancel()  # Cancels queued work; running work settles itself.
        raise timeout_error(deadline.total_seconds) from exc


def _run[T](deadline: QueryDeadline, call: Callable[[], T]) -> T:
    token = _DEADLINE.set(deadline)
    try:
        check_active(deadline)
        result = call()
        check_active(deadline)
        return result
    finally:
        _DEADLINE.reset(token)
