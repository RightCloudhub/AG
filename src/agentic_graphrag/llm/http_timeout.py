"""Bound connect/read/write timeouts by the original query deadline."""

import httpx

from agentic_graphrag.governance.budget import BudgetTracker
from agentic_graphrag.governance.execution import execution_timeout

CONNECT_TIMEOUT_SECONDS = 3.0
WRITE_TIMEOUT_SECONDS = 30.0


def effective_http_timeout(seconds: float, budget: BudgetTracker | None) -> float:
    """Clamp ``seconds`` against both ``BudgetTracker`` and ``ExecutionControl`` deadlines."""
    limit = execution_timeout(float(seconds))
    if budget is not None:
        limit = budget.request_timeout(limit)
    return limit


def provider_timeout(seconds: float, budget: BudgetTracker | None) -> httpx.Timeout:
    limit = effective_http_timeout(seconds, budget)
    connect = min(CONNECT_TIMEOUT_SECONDS, limit)
    return httpx.Timeout(
        connect=connect, read=limit, write=min(WRITE_TIMEOUT_SECONDS, limit), pool=connect
    )
