"""Trial planning: run seeds, B-12 step-down scale and balanced block order (B-08, B-12)."""

from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from agentic_graphrag.eval.public.corpus import sample_ids
from agentic_graphrag.eval.public.enums import AG_PAIR, ArmName, DatasetName, RunKind, StepDownLevel
from agentic_graphrag.eval.public.manifest import RunManifest, manifest_hash
from agentic_graphrag.eval.public.manifest_models import ArmSpec
from agentic_graphrag.eval.public.trials import TrialKey

STEP_DOWN_LABELS: dict[StepDownLevel, str] = {
    StepDownLevel.FULL: "full scale (all arms x all run seeds x frozen questions)",
    StepDownLevel.AG_AND_STOCHASTIC_SEEDS: (
        "B-12 level 1: >=3 seeds only for the AG pair and stochastic arms; "
        "deterministic arms 1 seed + repeat subset"
    ),
    StepDownLevel.ONE_SEED_NON_AG: "B-12 level 2: one seed for every non-AG arm",
    StepDownLevel.HALF_QUESTIONS: "B-12 level 3: level 2 + reduced questions per dataset",
}


def seeds_for(manifest: RunManifest, arm: ArmSpec, level: StepDownLevel) -> tuple[int, ...]:
    seeds = manifest.run_seeds
    if arm.name in AG_PAIR or level is StepDownLevel.FULL:
        return seeds
    if level is StepDownLevel.AG_AND_STOCHASTIC_SEEDS and arm.stochastic:
        return seeds
    return seeds[:1]


def questions_for(
    manifest: RunManifest, dataset: DatasetName, ids: Sequence[str], *, level: StepDownLevel
) -> list[str]:
    frozen = sorted(ids)
    if len(frozen) != len(set(frozen)):
        raise ValueError("duplicate frozen question IDs")
    if manifest.run_kind is RunKind.FINAL and len(frozen) != manifest.questions_per_dataset:
        raise ValueError("final planning requires all 1000 frozen questions per dataset")
    if level is StepDownLevel.HALF_QUESTIONS:
        seed = manifest.dataset(dataset).sampling_seed
        return sample_ids(frozen, manifest.ceiling.reduced_questions, seed)
    return frozen


def declared_cells(manifest: RunManifest) -> dict[tuple[ArmName, DatasetName, int], int]:
    """Expected cells, including level-1 repeat subsets, without loading gold questions."""
    level = manifest.ceiling.step_down_level
    count = manifest.questions_per_dataset
    if level is StepDownLevel.HALF_QUESTIONS:
        count = min(count, manifest.ceiling.reduced_questions)
    cells = {}
    for dataset in manifest.datasets:
        for arm in manifest.arms:
            for seed in seeds_for(manifest, arm, level):
                cells[(arm.name, dataset.name, seed)] = count
            if (
                level is StepDownLevel.AG_AND_STOCHASTIC_SEEDS
                and not arm.stochastic
                and arm.name not in AG_PAIR
            ):
                cells.update(
                    {
                        (arm.name, dataset.name, seed): min(
                            count, manifest.ceiling.deterministic_repeat_questions
                        )
                        for seed in manifest.run_seeds[1:]
                    }
                )
    return cells


def _repeat_keys(
    manifest: RunManifest, arm: ArmSpec, dataset: DatasetName, *, questions: list[str]
) -> list[tuple[int, list[str]]]:
    """Level 1: deterministic arms re-run a seeded subset on the remaining seeds."""
    if arm.name in AG_PAIR or arm.stochastic:
        return []
    subset = sample_ids(
        questions,
        manifest.ceiling.deterministic_repeat_questions,
        manifest.dataset(dataset).sampling_seed,
    )
    return [(seed, subset) for seed in manifest.run_seeds[1:]]


def plan_trials(
    manifest: RunManifest,
    question_ids: Mapping[DatasetName, Sequence[str]],
    *,
    level: StepDownLevel | None = None,
) -> list[TrialKey]:
    """Every expected trial at the chosen scale (default: the manifest's level)."""
    lvl = manifest.ceiling.step_down_level if level is None else level
    digest = manifest_hash(manifest)
    keys: list[TrialKey] = []
    for spec in manifest.datasets:
        questions = questions_for(manifest, spec.name, question_ids.get(spec.name, ()), level=lvl)
        for arm in manifest.arms:
            plan = [(seed, questions) for seed in seeds_for(manifest, arm, lvl)]
            if lvl is StepDownLevel.AG_AND_STOCHASTIC_SEEDS:
                plan += _repeat_keys(manifest, arm, spec.name, questions=questions)
            keys.extend(
                TrialKey(
                    manifest_hash=digest,
                    arm=arm.name,
                    dataset=spec.name,
                    run_seed=seed,
                    question_id=qid,
                )
                for seed, qids in plan
                for qid in qids
            )
    return keys


@dataclass(frozen=True)
class Block:
    """One arm's slice of a question block; blocks of different arms interleave."""

    arm: ArmName
    dataset: DatasetName
    run_seed: int
    index: int
    keys: tuple[TrialKey, ...]


def execution_order(manifest: RunManifest, keys: Sequence[TrialKey]) -> list[Block]:
    """Randomized blocks: per (dataset, seed, question block) the arm order is shuffled."""
    grouped: dict[tuple[DatasetName, int], dict[ArmName, list[TrialKey]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for key in keys:
        grouped[(key.dataset, key.run_seed)][key.arm].append(key)
    blocks: list[Block] = []
    for (dataset, seed), by_arm in sorted(grouped.items()):
        by_arm = {arm: sorted(rows, key=lambda k: k.question_id) for arm, rows in by_arm.items()}
        blocks.extend(_group_blocks(manifest, (dataset, seed), by_arm))
    return blocks


def _group_blocks(
    manifest: RunManifest,
    group: tuple[DatasetName, int],
    by_arm: Mapping[ArmName, list[TrialKey]],
) -> list[Block]:
    dataset, seed = group
    size = manifest.execution.block_size
    n_blocks = max((len(v) + size - 1) // size for v in by_arm.values())
    blocks: list[Block] = []
    for b in range(n_blocks):
        rng = random.Random(f"{manifest.execution.order_seed}:{dataset}:{seed}:{b}")
        arms = sorted(by_arm, key=lambda a: a.value)
        rng.shuffle(arms)
        chunks = ((arm, tuple(by_arm[arm][b * size : (b + 1) * size])) for arm in arms)
        blocks.extend(Block(arm, dataset, seed, b, chunk) for arm, chunk in chunks if chunk)
    return blocks
