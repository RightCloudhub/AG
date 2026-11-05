"""Admin & observability endpoints (ENT-02 / ENT-08).

Includes:
  GET  /v1/traces/{query_id}   — query trace lookup (admin)
  GET  /v1/budget/snapshot      — multi-level budget state (admin)
  GET  /v1/audit-events         — security event log (admin)
  GET  /metrics-prom            — Prometheus text exposition (public)
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request

from agentic_graphrag.api.envelope import MetaBody, ok
from agentic_graphrag.api.rbac import Role, require_role
from agentic_graphrag.api.routes.deps import service
from agentic_graphrag.api.tenant import request_tenant
from agentic_graphrag.app.errors import INVALID_INPUT, ApiError
from agentic_graphrag.core.json_types import JsonObject
from agentic_graphrag.core.tenancy import tenant_matches
from agentic_graphrag.observability.tier_metrics import Histogram, Labels, TierCounters

router = APIRouter(prefix="/v1", tags=["admin"])

# Prometheus content type per OpenMetrics spec
_PROM_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


# ---------------------------------------------------------------------------
# ENT-02: troubleshooting closure
# ---------------------------------------------------------------------------


@router.get("/traces/{query_id}", dependencies=[Depends(require_role(Role.ADMIN))])
def get_trace(query_id: str, request: Request) -> JsonObject:
    """Return trace spans for a given query_id (admin only)."""
    from agentic_graphrag.observability.trace import get_tracer

    ctx = get_tracer().get(query_id)
    if ctx is None or not tenant_matches(ctx.tenant_id, request_tenant(request)):
        raise ApiError(INVALID_INPUT, f"Unknown query_id: {query_id}", status_code=404)
    return ok(ctx.to_dict())


@router.get("/budget/snapshot", dependencies=[Depends(require_role(Role.ADMIN))])
def budget_snapshot(request: Request) -> JsonObject:
    """Multi-level budget usage snapshot (admin only)."""
    svc = service(request)
    if svc.multi_budget is None:
        return ok({})
    return ok(svc.multi_budget.snapshot(tenant_id=request_tenant(request)))


@dataclass
class AuditEventQuery:
    since: float | None = None
    until: float | None = None
    tenant_id: str | None = None
    action: str | None = None
    limit: int = 200


def _audit_event_query(
    *,
    since: float | None = Query(None),
    until: float | None = Query(None),
    tenant_id: str | None = Query(None),
    action: str | None = Query(None),
    limit: int = Query(200, ge=1, le=1000),
) -> AuditEventQuery:
    return AuditEventQuery(since, until, tenant_id, action, limit)


@router.get("/audit-events", dependencies=[Depends(require_role(Role.ADMIN))])
def list_audit_events(
    request: Request, q: Annotated[AuditEventQuery, Depends(_audit_event_query)]
) -> JsonObject:
    """List security/management audit events (admin only)."""
    from agentic_graphrag.governance.audit_events import get_audit_event_store

    store = get_audit_event_store()
    tenant_id = request_tenant(request)
    if q.tenant_id is not None and q.tenant_id != tenant_id:
        raise ApiError(INVALID_INPUT, "Tenant not found", status_code=404)
    events = store.list_events(
        since=q.since,
        until=q.until,
        tenant_id=tenant_id,
        action=q.action,
        limit=q.limit,
    )
    return ok(
        [e.to_dict() for e in events],
        meta=MetaBody(total=len(events), limit=q.limit),
    )


# ---------------------------------------------------------------------------
# ENT-08: Prometheus text exposition
# ---------------------------------------------------------------------------


def _prom_line(name: str, value: Any, labels: dict[str, str] | None = None) -> str:
    """Format a single Prometheus metric line."""
    if labels:
        lbl = ",".join(f'{k}="{v}"' for k, v in labels.items())
        return f"{name}{{{lbl}}} {value}"
    return f"{name} {value}"


def prometheus_metrics_text(*, tenant_id: str | None = None) -> str:
    """Convert MetricsRegistry summary to Prometheus exposition format."""
    from agentic_graphrag.observability.metrics import get_metrics

    s = get_metrics().summary(tenant_id=tenant_id)
    lines: list[str] = []

    lines.append("# HELP agr_queries_total Total queries processed")
    lines.append("# TYPE agr_queries_total counter")
    lines.append(_prom_line("agr_queries_total", s.get("count", 0)))
    lines.append("")

    lines.append("# HELP agr_latency_p50_ms Query latency P50 in milliseconds")
    lines.append("# TYPE agr_latency_p50_ms gauge")
    lines.append(_prom_line("agr_latency_p50_ms", s.get("latency_p50_ms", 0.0)))
    lines.append("")

    lines.append("# HELP agr_latency_p95_ms Query latency P95 in milliseconds")
    lines.append("# TYPE agr_latency_p95_ms gauge")
    lines.append(_prom_line("agr_latency_p95_ms", s.get("latency_p95_ms", 0.0)))
    lines.append("")

    lines.append("# HELP agr_latency_p99_ms Query latency P99 in milliseconds")
    lines.append("# TYPE agr_latency_p99_ms gauge")
    lines.append(_prom_line("agr_latency_p99_ms", s.get("latency_p99_ms", 0.0)))
    lines.append("")

    _labelled(
        lines,
        "agr_route_queries_total",
        "Queries by route",
        counts=s.get("route_counts"),
        label="route",
    )
    _labelled(
        lines, "agr_errors_total", "Errors by code", counts=s.get("error_counts"), label="code"
    )
    _labelled(
        lines,
        "agr_event_handler_failures_total",
        "Critical event handlers that failed after retries (alert on increase)",
        counts=s.get("event_handler_failures"),
        label="handler",
    )
    _degradation_family(lines, s.get("degradations"))
    _tier_families(lines, get_metrics().tier_counters(tenant_id))

    lines.append("# HELP agr_budget_trips_total Budget trip events")
    lines.append("# TYPE agr_budget_trips_total counter")
    lines.append(_prom_line("agr_budget_trips_total", s.get("budget_trips", 0)))
    lines.append("")

    return "\n".join(lines) + "\n"


def _tier_families(lines: list[str], tiers: TierCounters) -> None:
    """Tier latency / first-progress histograms and escalations (plan L-07)."""
    _histogram_family(
        lines, "agr_query_latency_ms", "Query latency by tier and outcome", series=tiers.latency
    )
    _histogram_family(
        lines,
        "agr_first_progress_ms",
        "Time to the first SSE progress frame",
        series=tiers.first_progress,
    )
    _labelled(
        lines,
        "agr_tier_escalations_total",
        "Fast attempts handed to Deep by reason",
        counts=tiers.escalations,
        label="reason",
    )


def _histogram_family(
    lines: list[str], name: str, help_text: str, *, series: Mapping[Labels, Histogram]
) -> None:
    if not series:
        return
    lines.append(f"# HELP {name} {help_text}")
    lines.append(f"# TYPE {name} histogram")
    for labels, hist in sorted(series.items()):
        base = dict(labels)
        for bound, count in zip(hist.bounds, hist.counts, strict=True):
            lines.append(_prom_line(f"{name}_bucket", count, {**base, "le": str(bound)}))
        lines.append(_prom_line(f"{name}_bucket", hist.total, {**base, "le": "+Inf"}))
        lines.append(_prom_line(f"{name}_sum", hist.sum_ms, base))
        lines.append(_prom_line(f"{name}_count", hist.total, base))
    lines.append("")


def _degradation_family(lines: list[str], rows: Sequence[Mapping[str, Any]] | None) -> None:
    """``agr_degradation_total{component,reason}`` — the two-label degradation counter (O-9)."""
    if not rows:
        return
    lines.append("# HELP agr_degradation_total Degraded dependency events by component and reason")
    lines.append("# TYPE agr_degradation_total counter")
    for row in rows:
        lines.append(
            _prom_line(
                "agr_degradation_total",
                row.get("count", 0),
                {"component": row.get("component", ""), "reason": row.get("reason", "")},
            )
        )
    lines.append("")


def _labelled(
    lines: list[str], name: str, help_text: str, *, counts: Mapping[str, int] | None, label: str
) -> None:
    """Append one labelled counter family: (name, help, {label_value: count}, label)."""
    if not counts:
        return
    lines.append(f"# HELP {name} {help_text}")
    lines.append(f"# TYPE {name} counter")
    for key, count in sorted(counts.items()):
        lines.append(_prom_line(name, count, {label: key}))
    lines.append("")
