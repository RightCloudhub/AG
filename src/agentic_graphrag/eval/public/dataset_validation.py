"""Validate sealed datasets against the manifest before indexing or scoring."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict

from agentic_graphrag.eval.public.corpus import IntegrityError, file_sha256, validate_disjoint
from agentic_graphrag.eval.public.enums import SplitName
from agentic_graphrag.eval.public.records import BenchQuestion

DATA_FILES = frozenset({"passages-final.jsonl", "passages-dev.jsonl", "questions.jsonl"})


class FreezeMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")
    manifest_hash: str
    provenance: str
    sampling_seed: int
    ids: dict[SplitName, tuple[str, ...]]
    files: dict[str, str]
    corpora: dict[str, str]


def read_freeze(root: Path, digest: str) -> FreezeMetadata:
    metadata = FreezeMetadata.model_validate_json((root / "freeze.json").read_text())
    if metadata.manifest_hash != digest:
        raise IntegrityError("frozen data belongs to a different manifest")
    names = {p.name for p in root.iterdir()}
    if set(metadata.files) != DATA_FILES or names != DATA_FILES | {"freeze.json"}:
        raise IntegrityError("unexpected or missing frozen artifact")
    for name, expected in metadata.files.items():
        path = root / name
        if path.is_symlink() or file_sha256(path) != expected:
            raise IntegrityError(f"frozen artifact changed: {name}")
    validate_disjoint(metadata.ids)
    if any(len(ids) != len(set(ids)) for ids in metadata.ids.values()):
        raise IntegrityError("duplicate frozen split IDs")
    return metadata


def validate_questions(questions: list[BenchQuestion], metadata: FreezeMetadata) -> None:
    by_id = {q.question_id: q for q in questions}
    if len(by_id) != len(questions):
        raise IntegrityError("duplicate evaluator question IDs")
    declared = {qid for ids in metadata.ids.values() for qid in ids}
    if not declared <= set(by_id):
        raise IntegrityError("frozen split references a missing question")
    final = set(metadata.ids.get(SplitName.FINAL, ()))
    heldout = {_question_key(by_id[qid]) for qid in final}
    if any(_question_key(by_id[qid]) in heldout for qid in declared - final):
        raise IntegrityError("development text overlaps a frozen final question")


def _question_key(question: BenchQuestion) -> str:
    return " ".join(question.question.split()).casefold()
