"""Regression coverage for rerank experiment isolation from persisted tenant stores."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

from agentic_graphrag.core.ports.stores import EntityRecord
from agentic_graphrag.stores.local_graph import LocalGraphStore

ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = ROOT / "scripts" / "rerank_eval.py"
_SPEC = importlib.util.spec_from_file_location("rerank_eval", _SCRIPT)
assert _SPEC and _SPEC.loader
rerank_eval = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(rerank_eval)


def _write_jsonl(path: Path, row: dict[str, object]) -> None:
    path.write_text(json.dumps(row) + "\n", encoding="utf-8")


def _write_fixtures(tmp_path: Path) -> tuple[Path, Path]:
    triples_path = tmp_path / "triples.jsonl"
    _write_jsonl(
        triples_path,
        {
            "head": {"name": "Seed Company", "type": "Company"},
            "relation": "PARENT_OF",
            "tail": {"name": "Child Company", "type": "Company"},
            "confidence": 0.95,
            "source_doc_id": "seed-doc",
            "source_chunk_id": "seed-doc:0",
        },
    )
    chunks_path = tmp_path / "chunks.jsonl"
    _write_jsonl(
        chunks_path,
        {
            "chunk_id": "seed-doc:0",
            "doc_id": "seed-doc",
            "text": "Seed Company is the parent of Child Company.",
            "index": 0,
        },
    )
    return triples_path, chunks_path


def test_build_experiment_preserves_shared_persisted_graph(tmp_path: Path, monkeypatch) -> None:
    graph_path = tmp_path / "graph.json"
    graph = LocalGraphStore(graph_path)
    graph.upsert_entities(
        [
            EntityRecord(
                id="tenant-entity",
                name="Tenant Alpha",
                type="Company",
                tenant_id="tenant-a",
            )
        ]
    )
    original_graph = graph_path.read_text(encoding="utf-8")
    triples_path, chunks_path = _write_fixtures(tmp_path)
    monkeypatch.setenv("AGR_PERSIST_LOCAL_STORES", "1")
    monkeypatch.setenv("AGR_RUNTIME_DIR", str(tmp_path))
    args = SimpleNamespace(out=tmp_path / "out", triples=triples_path, chunks=chunks_path)

    _config, _settings, bundle, _names = rerank_eval.build_experiment(args)
    try:
        persisted = graph_path.read_text(encoding="utf-8")
    finally:
        bundle.close()

    assert persisted == original_graph
    snapshot = json.loads(persisted)
    assert [
        (entity["id"], entity["tenant_id"], entity["name"]) for entity in snapshot["entities"]
    ] == [("tenant-entity", "tenant-a", "Tenant Alpha")]
