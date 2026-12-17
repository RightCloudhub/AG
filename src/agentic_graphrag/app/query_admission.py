"""Budget admission failures shared by JSON, SSE and retrieval diagnostics."""

from __future__ import annotations

from agentic_graphrag.app.errors import BUDGET_EXCEEDED, ApiError
from agentic_graphrag.app.query_settlement import BudgetSettlement
from agentic_graphrag.governance import audit_events
from agentic_graphrag.governance.budget import BudgetExceeded
from agentic_graphrag.observability.degradation import (
    REASON_AUDIT_WRITE_FAILED,
    ChannelStatus,
    record_degradation,
)
from agentic_graphrag.observability.metrics import get_metrics


def _budget_api_error(exc: BudgetExceeded, *, tenant_id: str = "", user_id: str = "") -> ApiError:
    get_metrics().record_budget_trip(tenant_id=tenant_id)
    try:
        audit_events.emit_audit_event(
            audit_events.BUDGET_EXCEEDED, outcome="denied", tenant_id=tenant_id, user_id=user_id
        )
    # ``audit_error`` must not shadow the BudgetExceeded argument used below.
    except Exception as audit_error:  # noqa: BLE001
        record_degradation(
            "audit_events", REASON_AUDIT_WRITE_FAILED, audit_error, severity=ChannelStatus.FAILED
        )
    return ApiError(
        BUDGET_EXCEEDED,
        "Query budget exceeded",
        status_code=429,
        details={"reason": str(exc)},
    )


def _reserve(settlement: BudgetSettlement) -> None:
    try:
        settlement.reserve()
    except BudgetExceeded as exc:
        raise _budget_api_error(
            exc, tenant_id=settlement.tenant_id, user_id=settlement.user_id
        ) from exc
