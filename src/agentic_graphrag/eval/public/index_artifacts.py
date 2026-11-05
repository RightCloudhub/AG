"""Immutable JSON index snapshots: resumed runs never rebuild a billed AG index."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from agentic_graphrag.core.ports.stores import ChunkRecord
from agentic_graphrag.eval.public.accounting import UsageLedger
from agentic_graphrag.eval.public.composition import check_prepared, isolated_bundle
from agentic_graphrag.eval.public.corpus import IntegrityError, file_sha256
from agentic_graphrag.eval.public.indexing import PreparedIndex
from agentic_graphrag.eval.public.records import iter_jsonl, read_models, write_jsonl
from agentic_graphrag.knowledge.graph_builder import load_triples_into_graph
from agentic_graphrag.knowledge.schema_check import Triple

FILES = frozenset({"chunks.jsonl", "triples.jsonl"})


def save_index(root: Path, index: PreparedIndex, *, manifest_hash: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    if (root / "index.json").exists():
        raise IntegrityError("an immutable index snapshot already exists")
    with (root / "chunks.jsonl").open("w", encoding="utf-8") as file:
        for chunk in index.chunks:
            file.write(json.dumps(asdict(chunk), ensure_ascii=False) + "\n")
    write_jsonl(root / "triples.jsonl", index.triples)
    metadata = {
        "manifest_hash": manifest_hash,
        "corpus_sha256": index.corpus_sha256,
        "passage_ids": sorted(index.passage_ids),
        "known_entities": index.known_entities,
        "relation_sources": index.relation_sources,
        "passages_with_triples": sorted(index.passages_with_triples),
        "stats": index.stats,
        "usage": index.usage.model_dump(mode="json"),
        "files": {name: file_sha256(root / name) for name in sorted(FILES)},
    }
    (root / "index.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")


def load_index(root: Path, *, manifest_hash: str, corpus: tuple[set[str], str]) -> PreparedIndex:
    metadata = _metadata(root, manifest_hash=manifest_hash, corpus=corpus)
    chunks = tuple(ChunkRecord(**row) for row in iter_jsonl(root / "chunks.jsonl"))
    triples = tuple(read_models(root / "triples.jsonl", Triple))
    _check_records(chunks, triples, corpus[0])
    bundle = isolated_bundle()
    if chunks:
        bundle.vector.ensure_collection(len(chunks[0].embedding or []))
    bundle.vector.upsert(list(chunks))
    bundle.fulltext.index(list(chunks))
    load_triples_into_graph(bundle.graph, list(triples), clear_first=False, pre_gated=True)
    return PreparedIndex(
        bundle=bundle,
        passage_ids=frozenset(corpus[0]),
        corpus_sha256=corpus[1],
        known_entities=tuple(metadata["known_entities"]),
        relation_sources={k: tuple(v) for k, v in metadata["relation_sources"].items()},
        passages_with_triples=frozenset(metadata["passages_with_triples"]),
        stats=metadata["stats"],
        usage=UsageLedger.model_validate(metadata["usage"]),
        chunks=chunks,
        triples=triples,
    )


def _metadata(root: Path, *, manifest_hash: str, corpus: tuple[set[str], str]) -> dict[str, Any]:
    metadata: dict[str, Any] = json.loads((root / "index.json").read_text())
    if metadata["manifest_hash"] != manifest_hash or set(metadata["files"]) != FILES:
        raise IntegrityError("prepared index belongs to another manifest or has invalid files")
    for name, digest in metadata["files"].items():
        if file_sha256(root / name) != digest:
            raise IntegrityError("prepared index artifact was modified")
    check_prepared(
        frozenset(metadata["passage_ids"]),
        metadata["corpus_sha256"],
        expected_ids=corpus[0],
        expected_sha256=corpus[1],
    )
    return metadata


def _check_records(
    chunks: tuple[ChunkRecord, ...], triples: tuple[Triple, ...], ids: set[str]
) -> None:
    if (
        len(chunks) != len(ids)
        or {c.chunk_id for c in chunks} != ids
        or any(t.source_chunk_id not in ids for t in triples)
    ):
        raise IntegrityError("index contains unexpected or missing source passages")
