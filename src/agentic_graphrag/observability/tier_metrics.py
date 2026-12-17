"""Tier latency histograms and percentiles with bounded labels (plan L-07).

Query IDs stay in traces. Failures, timeouts and escalations are reported beside
final-tier latency, so rerouting a slow request cannot hide it: ``initial_tier``
keeps a fast attempt that ended in deep inside the "initially fast" population.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

TIER_DIRECT = "direct"
TIER_FAST = "fast"
TIER_DEEP = "deep"
TIER_UNKNOWN = "unknown"
OUTCOME_SUCCESS = "success"
OUTCOME_ERROR = "error"
OUTCOME_TIMEOUT = "timeout"
CACHE_COLD = "cold"
CACHE_WARM = "warm"
LATENCY_BUCKETS_MS = (100, 250, 500, 1000, 2000, 4000, 8000, 15000, 30000, 60000)
FIRST_PROGRESS_BUCKETS_MS = (50, 100, 250, 500, 1000, 2000, 4000)
_TIER_BY_ROUTE = {
    "direct": TIER_DIRECT,
    "chitchat": TIER_DIRECT,
    "fast_path": TIER_FAST,
    "agentic": TIER_DEEP,
}
Labels = tuple[tuple[str, str], ...]


def tier_of(route: str) -> str:
    return _TIER_BY_ROUTE.get(route, TIER_UNKNOWN)


@dataclass
class Histogram:
    """Cumulative Prometheus histogram for one label set."""

    bounds: tuple[int, ...]
    counts: list[int] = field(default_factory=list)
    total: int = 0
    sum_ms: int = 0

    def __post_init__(self) -> None:
        self.counts = [0] * len(self.bounds)

    def observe(self, value_ms: int) -> None:
        self.total += 1
        self.sum_ms += value_ms
        for index, bound in enumerate(self.bounds):
            if value_ms <= bound:
                self.counts[index] += 1


@dataclass
class TierCounters:
    """Monotonic tier series (global, and one per tenant)."""

    latency: dict[Labels, Histogram] = field(default_factory=dict)
    first_progress: dict[Labels, Histogram] = field(default_factory=dict)
    escalations: dict[str, int] = field(default_factory=lambda: defaultdict(int))

    def observe(self, event: Mapping[str, Any]) -> None:
        tier = str(event.get("tier") or TIER_UNKNOWN)
        labels: Labels = (
            ("tier", tier),
            ("initial_tier", str(event.get("initial_tier") or tier)),
            ("requested_mode", str(event.get("requested_mode") or "omitted")),
            ("outcome", str(event.get("outcome") or OUTCOME_SUCCESS)),
            ("cache", str(event.get("cache_state") or CACHE_COLD)),
        )
        self._hist(self.latency, labels, LATENCY_BUCKETS_MS).observe(int(event["latency_ms"]))
        first = event.get("first_progress_ms")
        if first is not None:
            hist = self._hist(self.first_progress, (("tier", tier),), FIRST_PROGRESS_BUCKETS_MS)
            hist.observe(int(first))
        reason = str(event.get("escalation_reason") or "")
        if reason:
            self.escalations[reason] += 1

    @staticmethod
    def _hist(
        series: dict[Labels, Histogram], labels: Labels, bounds: tuple[int, ...]
    ) -> Histogram:
        return series.setdefault(labels, Histogram(bounds))


def _percentile(values: list[int], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return float(ordered[int(round((p / 100.0) * (len(ordered) - 1)))])


def _group(values: list[int]) -> dict[str, float]:
    return {
        "count": float(len(values)),
        "p50_ms": _percentile(values, 50),
        "p95_ms": _percentile(values, 95),
    }


def _latencies(rows: list[Mapping[str, Any]], key: str, default: str) -> dict[str, list[int]]:
    groups: dict[str, list[int]] = defaultdict(list)
    for row in rows:
        groups[str(row.get(key) or default)].append(int(row.get("latency_ms") or 0))
    return groups


def tier_summary(events: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """P50/P95 by final tier, requested mode and initial-fast, plus outcome counts."""
    rows = list(events)
    by_tier = _latencies(rows, "tier", TIER_UNKNOWN)
    by_mode = _latencies(rows, "requested_mode", "omitted")
    outcomes = _latencies(rows, "outcome", OUTCOME_SUCCESS)
    first = [int(r["first_progress_ms"]) for r in rows if r.get("first_progress_ms") is not None]
    return {
        "by_tier": {tier: _group(values) for tier, values in sorted(by_tier.items())},
        "by_requested_mode": {mode: _group(values) for mode, values in sorted(by_mode.items())},
        "initially_fast": _group(_latencies(rows, "initial_tier", "").get(TIER_FAST, [])),
        "first_progress": _group(first),
        "outcomes": {name: len(values) for name, values in sorted(outcomes.items())},
        "escalations": sum(1 for row in rows if row.get("escalation_reason")),
    }
