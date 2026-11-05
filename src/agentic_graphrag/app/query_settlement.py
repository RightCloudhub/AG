"""Settle one query's tenant/user budget reservation exactly once (plan L-06).

A query reserves an estimate before work starts. It is settled with its actual
usage on success *and* on failure — a failed or timed-out run still spent the
calls it made. A hard timeout defers settlement until the abandoned worker
finishes, so usage recorded after the 504 stays attributed to this query.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agentic_graphrag.app.wiring import cost_units_for_chain
from agentic_graphrag.governance.budget import BudgetTracker

if TYPE_CHECKING:
    from agentic_graphrag.app.query_service import QueryService

# Must match MultiLevelBudget.check_and_reserve defaults used by the API path.
RESERVE_CALLS = 1
RESERVE_TOKENS = 0
RESERVE_COST = 0.01


@dataclass
class BudgetSettlement:
    """Reservation handle: ``reserve`` once, then ``settle`` or ``defer`` once."""

    svc: QueryService
    tenant_id: str
    user_id: str
    reserved: bool = False
    settled: bool = False
    deferred: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def reserve(self) -> None:
        """Reserve the estimate; raises ``BudgetExceeded`` when over the limit."""
        budget = self.svc.multi_budget
        if budget is None:
            return
        budget.check_and_reserve(
            tenant_id=self.tenant_id,
            user_id=self.user_id,
            estimated_calls=RESERVE_CALLS,
            estimated_tokens=RESERVE_TOKENS,
            estimated_cost=RESERVE_COST,
        )
        self.reserved = True

    def settle(self, tracker: BudgetTracker | None, *, completed: bool = False) -> bool:
        """Commit actual usage once; a run that made no call and did not complete is free.

        Returns False when the reservation was already settled.
        """
        with self._lock:
            if self.settled:
                return False
            self.settled = True
        budget = self.svc.multi_budget
        if budget is None or not self.reserved:
            return True
        calls = tracker.llm_calls if tracker is not None else 0
        tokens = tracker.total_tokens if tracker is not None else 0
        budget.commit(
            tenant_id=self.tenant_id,
            user_id=self.user_id,
            llm_calls=calls,
            tokens=tokens,
            cost_units=cost_units_for_chain(calls) if (completed or calls or tokens) else 0.0,
            reserved_calls=RESERVE_CALLS,
            reserved_tokens=RESERVE_TOKENS,
            reserved_cost=RESERVE_COST,
        )
        return True

    def settle_usage(self, *, llm_calls: int, tokens: int) -> bool:
        """Settle from a finished chain's cost (same numbers the tracker holds)."""
        tracker = BudgetTracker(max_llm_calls=max(1, llm_calls + 1), max_tokens=tokens + 1)
        tracker.llm_calls = llm_calls
        tracker.prompt_tokens = tokens
        return self.settle(tracker, completed=True)

    def defer(self) -> None:
        """Mark settlement as owned by a still-running worker (hard timeout)."""
        self.deferred = True
