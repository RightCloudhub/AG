"""Bound connect/read/write timeouts by the original query deadline."""

import httpx

from agentic_graphrag.governance.budget import BudgetTracker

CONNECT_TIMEOUT_SECONDS = 3.0
WRITE_TIMEOUT_SECONDS = 30.0


def provider_timeout(seconds: float, budget: BudgetTracker | None) -> httpx.Timeout:
    if budget is not None:
        seconds = budget.request_timeout(seconds)
    connect = min(CONNECT_TIMEOUT_SECONDS, seconds)
    return httpx.Timeout(
        connect=connect, read=seconds, write=min(WRITE_TIMEOUT_SECONDS, seconds), pool=connect
    )
