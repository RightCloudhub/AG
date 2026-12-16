"""Complete receipts and the aggregate index/query envelope gate promotion."""

import math
from typing import Any

from agentic_graphrag.eval.public.accounting import UsageLedger
from agentic_graphrag.eval.public.manifest import RunManifest


def _measured(metric: dict[str, Any]) -> bool:
    value = metric.get("mean")
    return (
        metric.get("coverage") == 1
        and isinstance(value, (int, float))
        and math.isfinite(value)
        and value >= 0
    )


def cost_blockers(manifest: RunManifest, report: dict[str, Any]) -> list[str]:
    cells = report["cells"]
    problems = _query_cost_blockers(cells)
    if problems:
        return problems
    indexes = report.get("index_costs", [])
    expected = {(a.name.value, d.name.value) for a in manifest.arms for d in manifest.datasets}
    actual = {(c.get("arm"), c.get("dataset")) for c in indexes}
    if len(indexes) != len(expected) or actual != expected:
        return ["exactly one index cost per arm and dataset is required"]
    if any(not _index_measured(c) for c in indexes):
        return ["all index construction costs must be measured"]
    return _envelope_blockers(manifest, cells, indexes=indexes)


def _query_cost_blockers(cells: list[dict[str, Any]]) -> list[str]:
    fields = ("money_per_query", "tokens_per_query", "llm_calls_per_query")
    if any(not _measured(c.get("cost", {}).get(f, {})) for c in cells for f in fields):
        return ["complete monetary, token and call measurement coverage is required"]
    if any(c["cost"].get("latency_measured") != c["n"] for c in cells):
        return ["complete query latency measurements are required"]
    return []


def _index_measured(row: dict[str, Any]) -> bool:
    usage = UsageLedger.model_validate(row.get("usage", {}))
    values = (row.get("money"), row.get("construction_ms"), usage.provider_tokens)
    return row.get("status") == "executed" and all(
        isinstance(v, (int, float)) and math.isfinite(v) and v >= 0 for v in values
    )


def _unique_indexes(indexes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    for row in indexes:
        key = (row["dataset"], "shared" if row.get("shared_index") else row["arm"])
        prior = unique.get(key)
        if prior is not None and (prior["usage"], prior["money"]) != (row["usage"], row["money"]):
            raise ValueError("shared internal index receipts disagree across arms")
        unique[key] = row
    return list(unique.values())


def _envelope_blockers(
    manifest: RunManifest, cells: list[dict[str, Any]], *, indexes: list[dict[str, Any]]
) -> list[str]:
    ceiling = manifest.ceiling
    if ceiling.money is None or ceiling.provider_tokens is None:
        return ["aggregate money and provider-token ceilings must be declared"]
    indexes = _unique_indexes(indexes)
    money = sum(c["cost"]["money_per_query"]["mean"] * c["n"] for c in cells)
    money += sum(c["money"] for c in indexes)
    tokens = sum(c["cost"]["tokens_per_query"]["mean"] * c["n"] for c in cells)
    tokens += sum(UsageLedger.model_validate(c["usage"]).provider_tokens or 0 for c in indexes)
    if money > ceiling.money or tokens > ceiling.provider_tokens:
        return ["measured query and index spend exceeds the declared aggregate ceiling"]
    return []
