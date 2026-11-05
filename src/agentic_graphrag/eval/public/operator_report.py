"""Operator report artifacts; labels are read only by this evaluator-side module."""

from pathlib import Path
from typing import Any

from agentic_graphrag.eval.public import NOT_EXECUTED
from agentic_graphrag.eval.public.adapters_base import PrepareReport
from agentic_graphrag.eval.public.dataset_artifacts import FrozenDataset
from agentic_graphrag.eval.public.enums import ArmName, DatasetName
from agentic_graphrag.eval.public.journal_check import validate_journal
from agentic_graphrag.eval.public.manifest import RunManifest
from agentic_graphrag.eval.public.operator_io import write_json
from agentic_graphrag.eval.public.planning import declared_cells, plan_trials
from agentic_graphrag.eval.public.report import build_report
from agentic_graphrag.eval.public.report_md import render_markdown
from agentic_graphrag.eval.public.scoring import detector_for
from agentic_graphrag.eval.public.spike import spike_report
from agentic_graphrag.eval.public.trial_scores import ScoredTrial, score_states
from agentic_graphrag.eval.public.trials import TrialJournal


def template_report(manifest: RunManifest) -> dict[str, Any]:
    report = build_report(manifest, [], planned=[])
    report["cells"] = [
        {
            "arm": arm.value,
            "dataset": dataset.value,
            "seed": seed,
            "planned": count,
            "status": NOT_EXECUTED,
        }
        for (arm, dataset, seed), count in declared_cells(manifest).items()
    ]
    report["freeze_status"] = "Pending: independent development splits and run configuration"
    return report


def evaluate(
    manifest: RunManifest,
    datasets: list[FrozenDataset],
    *,
    root: Path,
    prepared: list[PrepareReport] | None = None,
) -> tuple[dict[str, Any], list[ScoredTrial]]:
    questions = {(d.name, q.question_id): q for d in datasets for q in d.questions}
    ids = {d.name: [q.question_id for q in d.questions] for d in datasets}
    planned = plan_trials(manifest, ids)
    journal = TrialJournal(root / "trials.jsonl")
    validation = validate_journal(journal, manifest, planned)
    if validation.errors:
        raise ValueError("; ".join(validation.errors[:5]))
    scored = score_states(
        journal.states(),
        questions,
        detector=detector_for(manifest.abstention_detector),
        cutoffs=manifest.context.recall_cutoffs,
        price=None,
        prices=manifest.prices,
        planned={key.id for key in planned},
    )
    report = build_report(
        manifest, scored, planned=planned, validation=validation, prepared=prepared or []
    )
    return report, scored


def write_report(root: Path, report: dict[str, Any]) -> None:
    write_json(root / "report.json", report)
    (root / "report.md").write_text(render_markdown(report), encoding="utf-8")


def write_spike(
    manifest: RunManifest,
    scored: list[ScoredTrial],
    *,
    root: Path,
    prepared: list[PrepareReport],
    decision: str | None = None,
) -> dict[str, Any]:
    indexing = {
        DatasetName(p.stats["dataset"]): {
            "status": "executed",
            **p.stats,
            "usage": p.usage.model_dump(mode="json"),
        }
        for p in prepared
        if p.arm is ArmName.AG_SINGLE_TIER
    }
    report = spike_report(manifest, scored, indexing=indexing, decision=decision)
    write_json(root / "spike.json", report)
    return report
