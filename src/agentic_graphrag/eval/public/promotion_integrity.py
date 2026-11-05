"""A metric pass is not a release decision without a complete final experiment."""

from typing import Any

from agentic_graphrag.eval.public.enums import AG_PAIR, RunKind
from agentic_graphrag.eval.public.manifest import RunManifest, manifest_hash
from agentic_graphrag.eval.public.planning import declared_cells
from agentic_graphrag.eval.public.promotion_cost import cost_blockers


def final_blockers(manifest: RunManifest, report: dict[str, Any]) -> list[str]:
    problems = []
    if manifest.run_kind is not RunKind.FINAL:
        problems.append("only frozen final live results can support promotion")
    if report.get("manifest", {}).get("manifest_sha256") != manifest_hash(manifest):
        problems.append("report manifest differs from the promotion manifest")
    if manifest.promotion.declared_on and manifest.promotion.declared_on > manifest.created:
        problems.append("promotion bounds were declared after the run manifest")
    return problems + _journal_blockers(manifest, report) + _cells_blockers(manifest, report)


def _journal_blockers(manifest: RunManifest, report: dict[str, Any]) -> list[str]:
    problems = []
    journal = report.get("journal_validation") or {}
    if report.get("status") != "complete" or not journal.get("ok"):
        problems.append("final journal is incomplete or invalid")
    if journal.get("unknown_spend_trials", 1):
        problems.append("final attempts have unknown provider spend")
    expected = sum(declared_cells(manifest).values())
    if journal.get("expected") != expected or journal.get("completed") != expected:
        problems.append("final journal counts differ from the declared experiment")
    return problems


def _cells_blockers(manifest: RunManifest, report: dict[str, Any]) -> list[str]:
    cells = report.get("cells", [])
    expected = {(a.value, d.value, s): n for (a, d, s), n in declared_cells(manifest).items()}
    actual = {(c.get("arm"), c.get("dataset"), c.get("seed")) for c in cells}
    if actual != set(expected) or len(cells) != len(expected):
        return ["exactly one cell for every declared arm, dataset and seed is required"]
    if any(not _complete(c, expected[(c["arm"], c["dataset"], c["seed"])]) for c in cells):
        return ["final cells must contain every declared question, including failed trials"]
    return _evidence_blockers(cells) + cost_blockers(manifest, report)


def _complete(cell: dict[str, Any], expected: int) -> bool:
    return cell.get("status") == "complete" and cell.get("planned") == cell.get("n") == expected


def _evidence_blockers(cells: list[dict[str, Any]]) -> list[str]:
    ag_cells = [c for c in cells if c["arm"] in AG_PAIR]
    for cell in ag_cells:
        evidence = cell.get("evidence", {})
        for key in ("context", "retrieved_all"):
            metric = evidence.get(key, {})
            if metric.get("measured") != cell["n"] or metric.get("mean") is None:
                return ["complete AG context and retrieved evidence measurement is required"]
    return []
