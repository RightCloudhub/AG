"""Tier load report: socket-level latency against the declared targets (plan L-11).

Pure functions so the harness can be checked offline. A latency target is only
"met" by a live cold run; anything else reports ``not_executed`` rather than
turning an offline timing into an SLO claim.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from typing import Any

FAST_P95_TARGET_MS = 8000
FIRST_PROGRESS_TARGET_MS = 2000
DEEP_ENVELOPE_MS = 60_000
STATUS_MET = "met"
STATUS_MISSED = "missed"
STATUS_NOT_EXECUTED = "not_executed"


@dataclass(frozen=True)
class LoadManifest:
    """Frozen workload description; every field is reported with the results."""

    target: str
    concurrency: int
    requests: int
    corpus: str = ""
    hardware: str = ""
    provider_model: str = ""
    cache_state: str = "cold"
    live: bool = False
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LoadSample:
    mode: str
    transport: str
    total_ms: int
    first_progress_ms: int | None = None
    tier: str = ""
    initial_tier: str = ""
    outcome: str = "success"
    cache: str = "unknown"
    engine: str = ""


def percentile(values: list[int], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return float(ordered[int(round((p / 100.0) * (len(ordered) - 1)))])


def _stats(values: list[int]) -> dict[str, Any]:
    return {
        "count": len(values),
        "p50_ms": percentile(values, 50),
        "p95_ms": percentile(values, 95),
    }


def _grouped(samples: list[LoadSample], attribute: str) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[int]] = defaultdict(list)
    for sample in samples:
        groups[str(getattr(sample, attribute) or "unknown")].append(sample.total_ms)
    return {name: _stats(values) for name, values in sorted(groups.items())}


def _target(value: float | None, limit: int, *, live: bool) -> dict[str, Any]:
    if not live or value is None:
        return {"status": STATUS_NOT_EXECUTED, "value_ms": value, "limit_ms": limit}
    status = STATUS_MET if value < limit else STATUS_MISSED
    return {"status": status, "value_ms": value, "limit_ms": limit}


def load_report(manifest: LoadManifest, rows: Iterable[LoadSample]) -> dict[str, Any]:
    samples = list(rows)
    initially_fast = [s.total_ms for s in samples if s.initial_tier == "fast"]
    first = [s.first_progress_ms for s in samples if s.first_progress_ms is not None]
    deep = [s.total_ms for s in samples if s.tier == "deep"]
    failures = [s for s in samples if s.outcome != "success"]
    cache_hits = sum(s.cache == "hit" for s in samples)
    live = _cold_live(manifest, cache_hits)
    return {
        "manifest": asdict(manifest),
        "sample_count": len(samples),
        "cache_hits": cache_hits,
        "by_tier": _grouped(samples, "tier"),
        "by_mode": _grouped(samples, "mode"),
        "by_transport": _grouped(samples, "transport"),
        "by_engine": _grouped(samples, "engine"),
        "initially_fast": _stats(initially_fast),
        "first_progress": _stats(first),
        "deep_first_progress": _deep_progress(samples),
        "failure_count": len(failures),
        "failure_rate": len(failures) / len(samples) if samples else None,
        "targets": {
            # Initially-fast, so an escalated request cannot leave the fast population.
            "fast_p95": _target(percentile(initially_fast, 95), FAST_P95_TARGET_MS, live=live),
            "first_progress_p95": _target(
                percentile(first, 95), FIRST_PROGRESS_TARGET_MS, live=live
            ),
            "deep_p95": _target(percentile(deep, 95), DEEP_ENVELOPE_MS, live=live),
        },
    }


def _cold_live(manifest: LoadManifest, cache_hits: int) -> bool:
    return manifest.live and manifest.cache_state == "cold" and cache_hits == 0


def _deep_progress(samples: list[LoadSample]) -> dict[str, Any]:
    streams = [
        s for s in samples if s.transport == "sse" and (s.mode == "deep" or s.tier == "deep")
    ]
    measured = [s.first_progress_ms for s in streams if s.first_progress_ms is not None]
    return {
        **_stats(measured),
        "missing": len(streams) - len(measured),
        "max_ms": max(measured) if measured else None,
    }


def parse_sse_events(lines: Iterable[str]) -> list[tuple[str, str]]:
    """(event, data) pairs from raw SSE lines; comment and heartbeat lines are ignored."""
    events: list[tuple[str, str]] = []
    fields: dict[str, str] = {}
    for line in lines:
        key, _, value = line.partition(":")
        if key in ("event", "data"):
            fields[key] = value.strip()
        elif not line.strip() and "event" in fields:
            events.append((fields["event"], fields.get("data", "")))
            fields = {}
    return events


def sample_from_answer(
    answer: Mapping[str, Any], *, mode: str, transport: str, timing: tuple[int, int | None]
) -> LoadSample:
    """Tier identity from the response; ``timing`` is client-measured (total, first frame)."""
    execution = (answer.get("metadata") or {}).get("execution") or {}
    tiers = {"fast_path": "fast", "agentic": "deep", "direct": "direct"}
    total_ms, first_ms = timing
    return LoadSample(
        mode=mode,
        transport=transport,
        total_ms=total_ms,
        first_progress_ms=first_ms,
        tier=tiers.get(str(execution.get("final_route")), ""),
        initial_tier=tiers.get(str(execution.get("initial_route")), ""),
        cache=str(execution.get("cache", "unknown")),
        engine=str(execution.get("engine", "")),
    )
