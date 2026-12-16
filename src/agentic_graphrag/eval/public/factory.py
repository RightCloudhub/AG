"""Six runnable arms with dataset-local stores and one frozen index for the AG pair."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

import yaml

from agentic_graphrag.config import AppConfig, Settings, resolve_path
from agentic_graphrag.eval.public.accounting import UsageLedger, ledger_from_calls
from agentic_graphrag.eval.public.adapters_base import AdapterResult, BenchAdapter, PrepareReport
from agentic_graphrag.eval.public.dataset_artifacts import FrozenDataset
from agentic_graphrag.eval.public.enums import ArmKind, ArmName, DatasetName
from agentic_graphrag.eval.public.factory_external import external_arm
from agentic_graphrag.eval.public.factory_internal import (
    common_config,
    internal_arm,
    prepare_internal,
)
from agentic_graphrag.eval.public.indexing import PreparedIndex
from agentic_graphrag.eval.public.manifest import RunManifest
from agentic_graphrag.eval.public.prepare_accounting import prior_index_usage
from agentic_graphrag.eval.public.records import Passage, QuestionInput
from agentic_graphrag.eval.public.spend_guard import SpendGuard


@dataclass
class DatasetAdapter:
    arm: ArmName
    datasets: dict[DatasetName, BenchAdapter] = field(default_factory=dict)

    def prepare(self, passages: list[Passage], corpus_sha256: str) -> PrepareReport:
        if not passages:
            raise ValueError("a public corpus cannot be empty")
        return self.datasets[passages[0].dataset].prepare(passages, corpus_sha256)

    def answer(self, question: QuestionInput, *, run_seed: int) -> AdapterResult:
        return self.datasets[question.dataset].answer(question, run_seed=run_seed)

    def close(self) -> None:
        for adapter in self.datasets.values():
            adapter.close()


@dataclass
class PreparedSuite:
    adapters: dict[ArmName, BenchAdapter] = field(default_factory=dict)
    indexes: dict[DatasetName, PreparedIndex] = field(default_factory=dict)
    reports: list[PrepareReport] = field(default_factory=list)
    index_usage: list[UsageLedger] = field(default_factory=list)

    def close(self) -> None:
        for adapter in self.adapters.values():
            adapter.close()
        for index in self.indexes.values():
            index.bundle.close()


def prepare_suite(
    manifest: RunManifest,
    datasets: list[FrozenDataset],
    *,
    settings: Settings,
    prior_usage: Sequence[UsageLedger] = (),
) -> PreparedSuite:
    base = AppConfig.model_validate(
        yaml.safe_load(resolve_path(manifest.base_config_path).read_text())
    )
    cfg = common_config(base, manifest)
    suite = PreparedSuite()
    guard = SpendGuard(manifest)
    for usage in [*prior_usage, *prior_index_usage(manifest, datasets)]:
        guard.add_usage(usage)
    guard.check_ceiling()
    routed = {arm.name: DatasetAdapter(arm.name) for arm in manifest.arms}
    suite.adapters = dict(routed)
    try:
        for dataset in datasets:
            _prepare_dataset(
                manifest,
                dataset,
                suite=suite,
                routed=routed,
                cfg=cfg,
                settings=settings,
                guard=guard,
            )
    except BaseException:
        suite.close()
        raise
    return suite


def _prepare_dataset(
    manifest: RunManifest,
    dataset: FrozenDataset,
    *,
    suite: PreparedSuite,
    routed: dict[ArmName, DatasetAdapter],
    cfg: AppConfig,
    settings: Settings,
    guard: SpendGuard,
) -> None:
    if any(arm.kind is not ArmKind.EXTERNAL for arm in manifest.arms):
        index = prepare_internal(manifest, dataset, cfg=cfg, settings=settings, guard=guard)
        suite.indexes[dataset.name] = index
        suite.index_usage.append(index.usage)
    for arm in manifest.arms:
        adapter: BenchAdapter
        if arm.kind is ArmKind.EXTERNAL:
            guard.check_ceiling()
            native = external_arm(manifest, arm, dataset=dataset, settings=settings)
            already_prepared = (native.workdir / "preparation.json").exists()
            native.prepare_limits = guard.remaining_limits()
            adapter = native
            routed[arm.name].datasets[dataset.name] = adapter
            report = adapter.prepare(dataset.passages, dataset.corpus_sha256)
            suite.index_usage.append(report.usage)
            if not already_prepared:
                guard.add_usage(report.usage)
        else:
            index = suite.indexes[dataset.name]
            adapter = internal_arm(
                manifest, arm, dataset=dataset, index=index, cfg=cfg, settings=settings
            )
            routed[arm.name].datasets[dataset.name] = adapter
            report = _internal_report(arm.name, arm.kind, index)
            if arm.kind is ArmKind.INTERNAL_AG:
                report = adapter.prepare(dataset.passages, dataset.corpus_sha256)
        suite.reports.append(
            report.model_copy(update={"stats": {**report.stats, "dataset": dataset.name.value}})
        )
        guard.check_ceiling()


def _internal_report(arm: ArmName, kind: ArmKind, index: PreparedIndex) -> PrepareReport:
    usage = index.usage
    if kind is ArmKind.INTERNAL_VECTOR and usage.charges is not None:
        usage = ledger_from_calls(
            [c.model_dump() for c in usage.charges if c.kind == "embedding"], scope="indexing"
        )
    return PrepareReport(
        arm=arm,
        passages=len(index.passage_ids),
        corpus_sha256=index.corpus_sha256,
        usage=usage,
        stats={"shared_index": True},
    )
