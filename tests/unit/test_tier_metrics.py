"""Tier latency, escalation and routing metrics (plan L-07, §3.3)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentic_graphrag.api.routes.admin import prometheus_metrics_text
from agentic_graphrag.eval.routing_eval import (
    CLASS_CHITCHAT,
    CLASS_MULTI_HOP,
    CLASS_SINGLE_HOP,
    ROUTE_DEEP,
    ROUTE_DIRECT,
    ROUTE_FAST,
    RoutedCase,
    case_from_chain,
    load_routing_set,
    routing_report,
    wilson_interval,
)
from agentic_graphrag.observability import metrics as metrics_module
from agentic_graphrag.observability.metrics import MetricsRegistry, QueryMetrics
from agentic_graphrag.observability.tier_metrics import (
    CACHE_WARM,
    OUTCOME_TIMEOUT,
    TIER_DEEP,
    TIER_FAST,
    tier_of,
    tier_summary,
)


def _metric(latency: int, **overrides) -> QueryMetrics:
    base = {"query_id": "q", "latency_ms": latency, "tenant_id": "t", "tier": TIER_FAST}
    return QueryMetrics(**{**base, **overrides})


@pytest.fixture
def registry(monkeypatch) -> MetricsRegistry:
    fresh = MetricsRegistry()
    monkeypatch.setattr(metrics_module, "_GLOBAL", fresh)
    return fresh


def test_rerouted_requests_stay_in_the_initially_fast_population(registry) -> None:
    registry.record(_metric(100, initial_tier=TIER_FAST))
    registry.record(
        _metric(9000, tier=TIER_DEEP, initial_tier=TIER_FAST, escalation_reason="weak_evidence")
    )
    tiers = registry.summary()["tiers"]
    assert tiers["by_tier"]["fast"]["p95_ms"] == 100
    assert tiers["initially_fast"]["count"] == 2
    assert tiers["initially_fast"]["p95_ms"] == 9000
    assert tiers["escalations"] == 1


def test_failures_and_cache_state_are_reported_apart(registry) -> None:
    registry.record(_metric(40, cache_state=CACHE_WARM))
    registry.record(_metric(5000, outcome=OUTCOME_TIMEOUT, tier=TIER_DEEP))
    tiers = registry.summary()["tiers"]
    assert tiers["outcomes"] == {"success": 1, "timeout": 1}
    text = prometheus_metrics_text()
    assert 'outcome="timeout"' in text
    assert 'cache="warm"' in text


def test_prometheus_histograms_are_cumulative_with_bounded_labels(registry) -> None:
    registry.record(_metric(300, first_progress_ms=20, requested_mode="fast"))
    registry.record(_metric(1500, escalation_reason="weak_evidence", requested_mode="fast"))
    text = prometheus_metrics_text()
    assert "# TYPE agr_query_latency_ms histogram" in text
    assert 'le="500"} 1' in text
    assert 'le="2000"} 2' in text
    assert 'le="+Inf"} 2' in text
    assert 'agr_first_progress_ms_bucket{tier="fast",le="50"} 1' in text
    assert 'agr_tier_escalations_total{reason="weak_evidence"} 1' in text
    assert "query_id" not in text


def test_tenant_series_stay_isolated(registry) -> None:
    registry.record(_metric(100, tenant_id="a"))
    registry.record(_metric(200, tenant_id="b"))
    assert registry.summary(tenant_id="a")["tiers"]["by_tier"]["fast"]["count"] == 1
    assert 'le="+Inf"} 1' in prometheus_metrics_text(tenant_id="a")


def test_tier_summary_handles_no_samples() -> None:
    summary = tier_summary([])
    assert summary["by_tier"] == {}
    assert summary["initially_fast"]["p95_ms"] == 0.0


@pytest.mark.parametrize(
    ("route", "tier"),
    [("chitchat", "direct"), ("fast_path", "fast"), ("agentic", "deep"), ("x", "unknown")],
)
def test_tier_of(route, tier) -> None:
    assert tier_of(route) == tier


def _case(label: str, initial: str, final: str | None = None, **kwargs) -> RoutedCase:
    return RoutedCase(label, initial, final or initial, **kwargs)


def test_routing_report_follows_the_metric_definitions() -> None:
    report = routing_report(
        [
            _case(CLASS_CHITCHAT, ROUTE_DIRECT),
            _case(CLASS_SINGLE_HOP, ROUTE_FAST, correct=True),
            _case(CLASS_SINGLE_HOP, ROUTE_DEEP),
            _case(CLASS_MULTI_HOP, ROUTE_DEEP),
            _case(CLASS_MULTI_HOP, ROUTE_FAST, ROUTE_DEEP),
            _case(CLASS_MULTI_HOP, ROUTE_FAST, correct=False, deep_correct=True),
        ]
    )
    assert report["false_fast_rate"]["numerator"] == 2
    assert report["false_fast_rate"]["denominator"] == 3
    assert report["escalation_recovery"]["rate"] == pytest.approx(0.5)
    assert report["incorrect_released_fast_rate"]["rate"] == pytest.approx(0.5)
    assert report["harmful_misrouting"]["count"] == 1
    assert report["routing_accuracy"]["numerator"] == 3
    assert report["confusion_matrix"][CLASS_MULTI_HOP][ROUTE_FAST] == 2


def test_unknown_correctness_stays_unmeasured() -> None:
    report = routing_report([_case(CLASS_SINGLE_HOP, ROUTE_FAST)])
    assert report["incorrect_released_fast_rate"]["rate"] is None
    assert report["correctness_coverage"]["rate"] == 0
    assert report["escalation_recovery"]["ci95"] is None


def test_unreviewed_false_fast_cases_do_not_report_zero_harm() -> None:
    report = routing_report(
        [
            _case(CLASS_MULTI_HOP, ROUTE_FAST),
            _case(CLASS_MULTI_HOP, ROUTE_FAST, correct=False, deep_correct=True),
        ]
    )
    harm = report["harmful_misrouting"]
    assert harm["count"] is None
    assert harm["observed_count"] == 1
    assert harm["unmeasured_candidates"] == 1
    assert harm["over_routed"]["denominator"] == 2
    assert harm["over_routed"]["rate"] is None
    assert harm["over_initially_fast"]["ci95"] is None


def test_wilson_interval_bounds() -> None:
    low, high = wilson_interval(5, 10)
    assert 0.2 < low < 0.5 < high < 0.8
    assert wilson_interval(0, 0) is None


def test_routing_set_rejects_unknown_labels(tmp_path: Path) -> None:
    path = tmp_path / "set.jsonl"
    path.write_text(json.dumps({"id": "1", "question": "q", "label": "other"}) + "\n", "utf-8")
    with pytest.raises(ValueError, match="unknown routing label"):
        load_routing_set(path)


def test_case_from_chain_reads_execution_identity() -> None:
    case = case_from_chain(
        {"label": CLASS_SINGLE_HOP}, {"initial_route": ROUTE_FAST, "final_route": ROUTE_DEEP}
    )
    assert (case.initial_route, case.final_route) == (ROUTE_FAST, ROUTE_DEEP)


def test_committed_routing_sets_are_labeled_drafts() -> None:
    for name in ("routing_dev", "routing_heldout"):
        rows = load_routing_set(Path("evals/datasets") / f"{name}.jsonl")
        assert rows and all(row["annotation_status"] == "draft_auto" for row in rows)
