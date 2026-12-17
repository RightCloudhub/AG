"""Routing quality metrics for the tier policy (plan §3.3, L-10).

Labels come from the routing set, never from the router. Correctness is
optional: an unlabeled or unadjudicated row stays unmeasured instead of counting
as correct, and forced-deep requests are excluded from classifier accuracy.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CLASS_CHITCHAT = "chitchat"
CLASS_SINGLE_HOP = "single_hop"
CLASS_MULTI_HOP = "multi_hop"
CLASSES = (CLASS_CHITCHAT, CLASS_SINGLE_HOP, CLASS_MULTI_HOP)
ROUTE_DIRECT = "direct"
ROUTE_FAST = "fast_path"
ROUTE_DEEP = "agentic"
EXPECTED_ROUTE = {
    CLASS_CHITCHAT: ROUTE_DIRECT,
    CLASS_SINGLE_HOP: ROUTE_FAST,
    CLASS_MULTI_HOP: ROUTE_DEEP,
}
WILSON_Z = 1.96


@dataclass(frozen=True)
class RoutedCase:
    """One routing-set question after execution."""

    label: str
    initial_route: str
    final_route: str
    correct: bool | None = None
    deep_correct: bool | None = None


def load_routing_set(path: Path) -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]
    for row in rows:
        if row.get("label") not in CLASSES:
            raise ValueError(f"unknown routing label in {row.get('id')}: {row.get('label')}")
    return rows


def wilson_interval(successes: int, total: int) -> tuple[float, float] | None:
    """95% Wilson score interval; None when nothing was measured."""
    if total == 0:
        return None
    rate = successes / total
    denominator = 1 + WILSON_Z**2 / total
    centre = (rate + WILSON_Z**2 / (2 * total)) / denominator
    margin = WILSON_Z * math.sqrt(rate * (1 - rate) / total + WILSON_Z**2 / (4 * total**2))
    return max(0.0, centre - margin / denominator), min(1.0, centre + margin / denominator)


def _rate(successes: int | None, total: int) -> dict[str, Any]:
    return {
        "numerator": successes,
        "denominator": total,
        "rate": successes / total if total and successes is not None else None,
        "ci95": wilson_interval(successes, total) if successes is not None else None,
    }


def confusion_matrix(cases: Iterable[RoutedCase]) -> dict[str, dict[str, int]]:
    counts: Counter[tuple[str, str]] = Counter((c.label, c.initial_route) for c in cases)
    routes = (ROUTE_DIRECT, ROUTE_FAST, ROUTE_DEEP)
    return {label: {r: counts[(label, r)] for r in routes} for label in CLASSES}


def _released_fast(case: RoutedCase) -> bool:
    return case.initial_route == ROUTE_FAST and case.final_route == ROUTE_FAST


def _harmful(cases: list[RoutedCase]) -> list[RoutedCase]:
    """Gold-deep questions released wrong by fast that matched forced-deep answered right."""
    return [
        c
        for c in cases
        if c.label == CLASS_MULTI_HOP
        and _released_fast(c)
        and c.correct is False
        and c.deep_correct is True
    ]


def _count(cases: list[RoutedCase], predicate: Callable[[RoutedCase], bool]) -> int:
    return len([case for case in cases if predicate(case)])


def _is_initially_fast(case: RoutedCase) -> bool:
    return case.initial_route == ROUTE_FAST


def _expected(case: RoutedCase) -> bool:
    return EXPECTED_ROUTE[case.label] == case.initial_route


def _is_incorrect(case: RoutedCase) -> bool:
    return case.correct is False


def _is_labeled(case: RoutedCase) -> bool:
    return case.correct is not None


def _released_labeled(rows: list[RoutedCase]) -> list[RoutedCase]:
    return list(filter(_is_labeled, filter(_released_fast, rows)))


def _false_fast_metrics(rows: list[RoutedCase]) -> dict[str, Any]:
    multi = [case for case in rows if case.label == CLASS_MULTI_HOP]
    false_fast = list(filter(_is_initially_fast, multi))
    recovered = _count(false_fast, lambda case: case.final_route == ROUTE_DEEP)
    return {
        "false_fast_rate": _rate(len(false_fast), len(multi)),
        "escalation_recovery": _rate(recovered, len(false_fast)),
    }


def _harm_metrics(rows: list[RoutedCase]) -> dict[str, Any]:
    harmful = len(_harmful(rows))
    candidates = [c for c in rows if c.label == CLASS_MULTI_HOP and _released_fast(c)]
    unknown = sum(c.correct is None or c.deep_correct is None for c in candidates)
    measured = harmful if unknown == 0 else None
    return {
        "count": measured,
        "observed_count": harmful,
        "unmeasured_candidates": unknown,
        "over_routed": _rate(measured, len(rows)),
        "over_initially_fast": _rate(measured, _count(rows, _is_initially_fast)),
    }


def routing_report(cases: Iterable[RoutedCase]) -> dict[str, Any]:
    """Definitions follow the §3.3 metric table."""
    rows = list(cases)
    released = _released_labeled(rows)
    return {
        "class_counts": dict(Counter(case.label for case in rows)),
        "confusion_matrix": confusion_matrix(rows),
        "routing_accuracy": _rate(_count(rows, _expected), len(rows)),
        **_false_fast_metrics(rows),
        "incorrect_released_fast_rate": _rate(_count(released, _is_incorrect), len(released)),
        "harmful_misrouting": _harm_metrics(rows),
        "correctness_coverage": _rate(_count(rows, _is_labeled), len(rows)),
    }


def case_from_chain(row: Mapping[str, Any], execution: Mapping[str, Any]) -> RoutedCase:
    """Pair a routing-set row with a chain's ``metadata.execution``."""
    return RoutedCase(
        label=str(row["label"]),
        initial_route=str(execution.get("initial_route") or ""),
        final_route=str(execution.get("final_route") or ""),
    )
