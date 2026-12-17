"""Shared query-service telemetry helpers."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from agentic_graphrag.core.reasoning import ReasoningChain
from agentic_graphrag.governance.audit_store import AuditStore
from agentic_graphrag.governance.budget import LLM_BY_ROLE_KEY
from agentic_graphrag.observability.degradation import (
    REASON_AUDIT_WRITE_FAILED,
    ChannelStatus,
    record_degradation,
)
from agentic_graphrag.observability.metrics import QueryMetrics, get_metrics
from agentic_graphrag.observability.tier_metrics import (
    CACHE_COLD,
    CACHE_WARM,
    OUTCOME_ERROR,
    OUTCOME_SUCCESS,
    OUTCOME_TIMEOUT,
    TIER_DEEP,
    tier_of,
)

if TYPE_CHECKING:
    from agentic_graphrag.app.query_exec import QueryExecution

EXECUTION_KEY = "execution"
TIMEOUT_STATUS = 504


def save_chain_audit(audit_store: AuditStore | None, chain: ReasoningChain) -> bool:
    """Persist a chain to the audit store; record (never raise) on failure.

    A bare ``except: pass`` here let compliance records vanish silently — the
    query looked successful with no audit trail behind it (BL-10).
    """
    if audit_store is None:
        return False
    try:
        audit_store.save(chain)
    except Exception as exc:
        record_degradation(
            "audit_store",
            REASON_AUDIT_WRITE_FAILED,
            exc,
            severity=ChannelStatus.FAILED,
            query_id=chain.query_id,
        )
        return False
    return True


def record_metrics(chain: ReasoningChain, *, tenant_id: str, user_id: str) -> None:
    meta = chain.metadata or {}
    execution = cast(dict[str, object], meta.get(EXECUTION_KEY) or {})
    first_progress = execution.get("first_progress_ms")
    get_metrics().record(
        QueryMetrics(
            query_id=chain.query_id,
            route=chain.route,
            hops=len(chain.steps),
            llm_calls=chain.cost.llm_calls,
            tokens=chain.cost.tokens,
            tool_calls=sum(len(step.tool_calls) for step in chain.steps),
            latency_ms=chain.cost.latency_ms,
            status=chain.status.value if chain.status else "",
            tenant_id=tenant_id,
            user_id=user_id,
            llm_by_role=meta.get(LLM_BY_ROLE_KEY) or {},
            tier=tier_of(str(execution.get("final_route") or chain.route)),
            initial_tier=tier_of(str(execution.get("initial_route") or chain.route)),
            requested_mode=str(execution.get("requested_mode") or "omitted"),
            engine=str(execution.get("engine") or ""),
            escalation_reason=str(execution.get("escalation_reason") or ""),
            outcome=OUTCOME_SUCCESS,
            cache_state=CACHE_WARM if execution.get("cache") == "hit" else CACHE_COLD,
            first_progress_ms=first_progress if isinstance(first_progress, int) else None,
        )
    )


def record_failure(execution: QueryExecution, exc: BaseException) -> None:
    """Failed and timed-out runs stay visible in tier latency (plan L-07)."""
    timed_out = getattr(exc, "status_code", None) == TIMEOUT_STATUS or (
        type(exc).__name__ == "DeadlineExceeded"
    )
    code = str(getattr(exc, "code", "") or type(exc).__name__)
    get_metrics().record(
        QueryMetrics(
            query_id=execution.query_id,
            latency_ms=execution.deadline.elapsed_ms(),
            status="error",
            tenant_id=execution.tenant_id,
            user_id=execution.user_id,
            error_code=code,
            tier=TIER_DEEP if execution.policy.force_deep else "",
            requested_mode=execution.policy.requested_mode,
            outcome=OUTCOME_TIMEOUT if timed_out else OUTCOME_ERROR,
            first_progress_ms=execution.marks.get("first_progress_ms"),
        )
    )
