"""Public benchmark operator CLI. Live head-to-head runs are explicitly opt-in."""

from __future__ import annotations

import argparse
import dataclasses
import json
from pathlib import Path
from typing import Any

import yaml

from agentic_graphrag.config import Settings, resolve_path
from agentic_graphrag.eval.public import NOT_EXECUTED
from agentic_graphrag.eval.public.adapters_base import PrepareReport
from agentic_graphrag.eval.public.dataset_artifacts import (
    FrozenDataset,
    freeze_dataset,
    load_dataset,
)
from agentic_graphrag.eval.public.enums import RunKind
from agentic_graphrag.eval.public.estimate import UnitCosts, estimate_run
from agentic_graphrag.eval.public.factory import PreparedSuite, prepare_suite
from agentic_graphrag.eval.public.indexing import graph_coverage
from agentic_graphrag.eval.public.manifest import RunManifest, load_manifest
from agentic_graphrag.eval.public.operator_io import run_writer, write_json
from agentic_graphrag.eval.public.operator_report import (
    evaluate,
    template_report,
    write_report,
    write_spike,
)
from agentic_graphrag.eval.public.operator_status import execution_status
from agentic_graphrag.eval.public.planning import plan_trials
from agentic_graphrag.eval.public.preflight import preflight_blockers
from agentic_graphrag.eval.public.promotion import promotion_report
from agentic_graphrag.eval.public.promotion_evidence import PromotionEvidence
from agentic_graphrag.eval.public.runner import Runner
from agentic_graphrag.eval.public.trials import TrialJournal


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("preflight", "freeze", "plan", "prepare", "run", "resume", "report"):
        child = sub.add_parser(command)
        if command in {"prepare", "run", "resume"}:
            child.add_argument(
                "--live", action="store_true", help="explicitly permit paid provider calls"
            )
        if command == "report":
            child.add_argument("--template", action="store_true")
    sub.add_parser("spike-report").add_argument(
        "--decision", choices=["continue", "revise_schema", "rescope"]
    )
    sub.add_parser("estimate").add_argument("--unit-costs", required=True)
    sub.add_parser("promotion").add_argument(
        "--evidence", help="hashed live-load and human-review artifacts"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    manifest = None
    try:
        manifest = load_manifest(resolve_path(args.manifest))
        result = dispatch(manifest, args)
    except (ValueError, OSError, RuntimeError, yaml.YAMLError) as exc:
        print(
            json.dumps(
                {
                    "status": "error",
                    "execution_status": execution_status(manifest),
                    "error": str(exc),
                },
                ensure_ascii=False,
            )
        )
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 2 if result.get("blockers") or result.get("aborted") else 0


def dispatch(manifest: RunManifest, args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "preflight":
        blockers = preflight_blockers(manifest, has_credentials=bool(Settings().llm_api_key))
        return {"status": "ready" if not blockers else NOT_EXECUTED, "blockers": blockers}
    with run_writer(manifest) as root:
        if args.command == "freeze":
            return {"datasets": [freeze_dataset(manifest, spec) for spec in manifest.datasets]}
        if args.command == "report" and args.template:
            report = template_report(manifest)
            write_report(root, report)
            return {"status": report["status"], "report": str(root / "report.md")}
        return _with_data(manifest, args, root=root)


def _with_data(manifest: RunManifest, args: argparse.Namespace, *, root: Path) -> dict[str, Any]:
    datasets = [load_dataset(manifest, spec) for spec in manifest.datasets]
    ids = {d.name: [q.question_id for q in d.questions] for d in datasets}
    if args.command == "plan":
        keys = plan_trials(manifest, ids)
        write_json(root / "planned.json", [key.model_dump(mode="json") for key in keys])
        return {"planned_trials": len(keys), "scale": int(manifest.ceiling.step_down_level)}
    if args.command in {"prepare", "run", "resume"}:
        return _execute(manifest, datasets, args=args, root=root)
    if args.command == "estimate":
        units = UnitCosts.model_validate_json(resolve_path(args.unit_costs).read_text())
        result = estimate_run(
            manifest,
            units,
            questions={d.name: len(d.questions) for d in datasets},
            passages={d.name: len(d.passages) for d in datasets},
        )
        write_json(root / "estimate.json", result)
        return result
    return _make_reports(manifest, datasets, args=args, root=root)


def _make_reports(
    manifest: RunManifest, datasets: list[FrozenDataset], *, args: argparse.Namespace, root: Path
) -> dict[str, Any]:
    prepared = _prepared_reports(root)
    report, scored = evaluate(manifest, datasets, root=root, prepared=prepared)
    write_report(root, report)
    if args.command == "spike-report":
        return write_spike(manifest, scored, root=root, prepared=prepared, decision=args.decision)
    if args.command == "promotion":
        evidence = (
            PromotionEvidence.model_validate_json(resolve_path(args.evidence).read_text())
            if args.evidence
            else None
        )
        result = promotion_report(manifest, report, evidence=evidence)
        write_json(root / "promotion.json", result)
        return result
    return {"status": report["status"], "report": str(root / "report.md")}


def _execute(
    manifest: RunManifest, datasets: list[FrozenDataset], *, args: argparse.Namespace, root: Path
) -> dict[str, Any]:
    settings = Settings()
    blockers = _execution_blockers(manifest, args, settings)
    if blockers:
        return {"status": execution_status(manifest), "blockers": blockers}
    # Validate resume before any indexing or provider calls.
    evaluate(manifest, datasets, root=root)
    journal = TrialJournal(root / "trials.jsonl")
    prior_usage = [state.usage() for state in journal.states().values() if state.attempt_starts]
    suite = prepare_suite(manifest, datasets, settings=settings, prior_usage=prior_usage)
    try:
        _record_preparation(suite, datasets, root)
        if args.command == "prepare":
            return {"status": "prepared", "indexes": len(suite.reports)}
        ids = {d.name: [q.question_id for q in d.questions] for d in datasets}
        questions = {(d.name, q.question_id): q.to_input() for d in datasets for q in d.questions}
        runner = Runner(
            manifest,
            suite.adapters,
            TrialJournal(root / "trials.jsonl"),
            questions=questions,
            index_usage=suite.index_usage,
        )
        summary = runner.run(plan_trials(manifest, ids))
        report, _scored = evaluate(manifest, datasets, root=root, prepared=suite.reports)
        write_report(root, report)
        return {
            **dataclasses.asdict(summary),
            "report": str(root / "report.md"),
            "run_kind": manifest.run_kind.value,
        }
    finally:
        suite.close()


def _execution_blockers(
    manifest: RunManifest, args: argparse.Namespace, settings: Settings
) -> list[str]:
    if manifest.run_kind is RunKind.FIXTURE:
        return []
    if not args.live:
        raise ValueError("live benchmarks require --live; no provider calls were made")
    return preflight_blockers(manifest, has_credentials=bool(settings.llm_api_key))


def _record_preparation(suite: PreparedSuite, datasets: list[FrozenDataset], root: Path) -> None:
    for dataset in datasets:
        index = suite.indexes.get(dataset.name)
        if index is None:
            continue
        support = {pid for q in dataset.questions for pid in q.gold.supporting_passage_ids}
        coverage = graph_coverage(index, support)
        suite.reports = [
            p.model_copy(update={"stats": {**p.stats, "graph_coverage": coverage}})
            if p.stats.get("dataset") == dataset.name.value and p.stats.get("shared_index")
            else p
            for p in suite.reports
        ]
    write_json(root / "preparation.json", [p.model_dump(mode="json") for p in suite.reports])


def _prepared_reports(root: Path) -> list[PrepareReport]:
    path = root / "preparation.json"
    return (
        [PrepareReport.model_validate(row) for row in json.loads(path.read_text())]
        if path.exists()
        else []
    )
