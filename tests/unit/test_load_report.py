"""Tier load report: targets are only claimed by live cold runs (plan L-11)."""

from __future__ import annotations

from agentic_graphrag.eval.load_report import (
    STATUS_MET,
    STATUS_MISSED,
    STATUS_NOT_EXECUTED,
    LoadManifest,
    LoadSample,
    load_report,
    parse_sse_events,
    sample_from_answer,
)


def _manifest(**overrides) -> LoadManifest:
    return LoadManifest(target="http://x", concurrency=2, requests=3, **overrides)


def _sample(total: int, **overrides) -> LoadSample:
    base = {"mode": "fast", "transport": "sse", "tier": "fast", "initial_tier": "fast"}
    return LoadSample(total_ms=total, **{**base, **overrides})


def test_offline_timings_never_become_slo_claims() -> None:
    report = load_report(_manifest(), [_sample(10, first_progress_ms=1)])
    assert {t["status"] for t in report["targets"].values()} == {STATUS_NOT_EXECUTED}


def test_warm_runs_do_not_satisfy_cold_targets() -> None:
    report = load_report(_manifest(live=True, cache_state="warm"), [_sample(10)])
    assert report["targets"]["fast_p95"]["status"] == STATUS_NOT_EXECUTED


def test_live_cold_run_evaluates_targets() -> None:
    samples = [_sample(100, first_progress_ms=50), _sample(9000, first_progress_ms=3000)]
    report = load_report(_manifest(live=True), samples)
    assert report["targets"]["fast_p95"]["status"] == STATUS_MISSED
    assert report["targets"]["first_progress_p95"]["status"] == STATUS_MISSED
    ok = load_report(_manifest(live=True), [_sample(100, first_progress_ms=50)])
    assert ok["targets"]["fast_p95"]["status"] == STATUS_MET


def test_escalated_requests_count_against_the_fast_target() -> None:
    samples = [_sample(100), _sample(40_000, tier="deep", initial_tier="fast")]
    report = load_report(_manifest(live=True), samples)
    assert report["initially_fast"]["count"] == 2
    assert report["targets"]["fast_p95"]["status"] == STATUS_MISSED
    assert report["by_tier"]["fast"]["p95_ms"] == 100


def test_failures_stay_visible() -> None:
    report = load_report(_manifest(), [_sample(100), _sample(50, outcome="http_504")])
    assert report["failure_count"] == 1
    assert report["failure_rate"] == 0.5


def test_empty_run_reports_nothing_measured() -> None:
    report = load_report(_manifest(live=True), [])
    assert report["failure_rate"] is None
    assert report["targets"]["fast_p95"]["status"] == STATUS_NOT_EXECUTED


def test_parse_sse_ignores_heartbeats() -> None:
    lines = [": ping", "", "event: thinking", 'data: {"a": 1}', "", "event: answer", "data: {}", ""]
    assert parse_sse_events(lines) == [("thinking", '{"a": 1}'), ("answer", "{}")]


def test_sample_reads_execution_identity() -> None:
    answer = {"metadata": {"execution": {"initial_route": "fast_path", "final_route": "agentic"}}}
    sample = sample_from_answer(answer, mode="fast", transport="sse", timing=(120, 5))
    assert (sample.initial_tier, sample.tier) == ("fast", "deep")
    assert (sample.total_ms, sample.first_progress_ms) == (120, 5)
