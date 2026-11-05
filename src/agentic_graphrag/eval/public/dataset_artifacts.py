"""Convert and seal evaluator-only labels separately from the permitted corpus."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from agentic_graphrag.config import resolve_path
from agentic_graphrag.eval.public.composition import workspace_path
from agentic_graphrag.eval.public.converters import Conversion, convert_dataset
from agentic_graphrag.eval.public.corpus import (
    FrozenSplits,
    IntegrityError,
    check_sources,
    corpus_sha256,
    file_sha256,
    freeze_splits,
    sample_ids,
    validate_corpus,
)
from agentic_graphrag.eval.public.dataset_validation import (
    FreezeMetadata,
    read_freeze,
    validate_questions,
)
from agentic_graphrag.eval.public.enums import DatasetName, RunKind, SplitName
from agentic_graphrag.eval.public.manifest import RunManifest, manifest_hash
from agentic_graphrag.eval.public.manifest_models import DatasetSpec
from agentic_graphrag.eval.public.records import BenchQuestion, Passage, read_models, write_jsonl


@dataclass(frozen=True)
class FrozenDataset:
    name: DatasetName
    passages: list[Passage]
    questions: list[BenchQuestion]
    corpus_sha256: str


def source_paths(spec: DatasetSpec) -> list[Path]:
    values = (
        spec.final_questions_path,
        spec.dev_questions_path,
        spec.corpus_path,
        spec.dev_corpus_path,
        spec.upstream_final_ids_path,
    )
    return [resolve_path(value) for value in values if value]


def _convert(spec: DatasetSpec, *, dev: bool) -> Conversion:
    path = spec.dev_questions_path if dev else spec.final_questions_path
    corpus = (spec.dev_corpus_path or spec.corpus_path) if dev else spec.corpus_path
    if not path:
        return Conversion()
    result = convert_dataset(
        resolve_path(path), spec.name, corpus_path=resolve_path(corpus) if corpus else None
    )
    if result.issues:
        raise IntegrityError("; ".join(result.issues[:5]))
    ids = [q.question_id for q in result.questions]
    if len(ids) != len(set(ids)) or any(qid in {"", "None"} for qid in ids):
        raise IntegrityError("missing or duplicate source question IDs")
    return result


def _splits(spec: DatasetSpec, final: Conversion, dev: Conversion) -> FrozenSplits:
    upstream = (
        json.loads(resolve_path(spec.upstream_final_ids_path).read_text())
        if spec.upstream_final_ids_path
        else None
    )
    frozen = freeze_splits(
        spec,
        [q.question_id for q in final.questions],
        [q.question_id for q in dev.questions],
        upstream_final=upstream,
    )
    if len(frozen.get(SplitName.FINAL)) != spec.final_size:
        raise IntegrityError("final question count differs from the declared freeze")
    return frozen


def _separate(final: Conversion, dev: Conversion, splits: FrozenSplits) -> None:
    final_ids = set(splits.get(SplitName.FINAL))
    heldout = {
        " ".join(q.question.split()).casefold()
        for q in final.questions
        if q.question_id in final_ids
    }
    for question in dev.questions:
        if (
            question.question_id not in final_ids
            and " ".join(question.question.split()).casefold() in heldout
        ):
            raise IntegrityError(
                "dev question text duplicates a frozen final question under another ID"
            )


def freeze_dataset(manifest: RunManifest, spec: DatasetSpec) -> dict[str, object]:
    fixture = manifest.run_kind is RunKind.FIXTURE
    problems = [] if fixture else check_sources(spec, source_paths(spec), resolve_path("."))
    if problems:
        raise IntegrityError("; ".join(problems))
    root = workspace_path(manifest, "frozen", spec.name.value)
    if root.exists():
        load_dataset(manifest, spec)
        return read_freeze(root, manifest_hash(manifest)).model_dump(mode="json")
    final, dev = _convert(spec, dev=False), _convert(spec, dev=True)
    if fixture:
        dev = final
        splits = FrozenSplits(
            {SplitName.DEV: tuple(q.question_id for q in dev.questions)},
            "offline_fixture",
            spec.sampling_seed,
        )
    else:
        splits = _splits(spec, final, dev)
        _separate(final, dev, splits)
    root.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".freeze-", dir=root.parent) as staging:
        stage = Path(staging) / "sealed"
        stage.mkdir()
        metadata = _write_freeze(stage, manifest, final=final, dev=dev, splits=splits)
        stage.rename(root)
    return metadata


def _write_freeze(
    root: Path, manifest: RunManifest, *, final: Conversion, dev: Conversion, splits: FrozenSplits
) -> dict[str, object]:
    write_jsonl(root / "passages-final.jsonl", final.passages.values())
    write_jsonl(root / "passages-dev.jsonl", dev.passages.values())
    questions = {q.question_id: q for q in [*dev.questions, *final.questions]}
    write_jsonl(root / "questions.jsonl", questions.values())
    metadata: dict[str, object] = {
        "manifest_hash": manifest_hash(manifest),
        "provenance": splits.provenance,
        "sampling_seed": splits.sampling_seed,
        "ids": dict(splits.ids),
        "files": {p.name: file_sha256(p) for p in root.glob("*.jsonl")},
        "corpora": {
            "final": corpus_sha256(final.passages.values()),
            "dev": corpus_sha256(dev.passages.values()),
        },
    }
    (root / "freeze.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    return metadata


def load_dataset(manifest: RunManifest, spec: DatasetSpec) -> FrozenDataset:
    root = workspace_path(manifest, "frozen", spec.name.value)
    metadata = read_freeze(root, manifest_hash(manifest))
    final = manifest.split is SplitName.FINAL
    corpus_name = "final" if final else "dev"
    passages = read_models(root / f"passages-{corpus_name}.jsonl", Passage)
    expected = spec.expected_passages if final else spec.dev_expected_passages
    pinned = spec.corpus_sha256 if final else spec.dev_corpus_sha256
    digest = validate_corpus(passages, expected_count=expected, expected_sha256=pinned)
    if metadata.corpora[corpus_name] != digest:
        raise IntegrityError("frozen corpus digest changed")
    questions = read_models(root / "questions.jsonl", BenchQuestion)
    validate_questions(questions, metadata)
    chosen = _chosen_ids(manifest, spec, metadata)
    selected = [q for q in questions if q.question_id in chosen]
    if any(q.dataset is not spec.name for q in selected) or any(
        p.dataset is not spec.name for p in passages
    ):
        raise IntegrityError("frozen data contains another dataset")
    return FrozenDataset(spec.name, passages, selected, digest)


def _chosen_ids(manifest: RunManifest, spec: DatasetSpec, metadata: FreezeMetadata) -> set[str]:
    ids = metadata.ids.get(manifest.split, ())
    if manifest.run_kind is not RunKind.FIXTURE and len(ids) < manifest.questions_per_dataset:
        raise IntegrityError(
            f"{spec.name}: {manifest.split} split has insufficient disjoint questions"
        )
    return set(sample_ids(ids, manifest.questions_per_dataset, spec.sampling_seed))
