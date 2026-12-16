"""Standalone exports cannot revive content superseded by document indexing."""

import pytest

from agentic_graphrag.cli.index_cmd import _index_bm25, _persist_memory_vectors
from agentic_graphrag.config import AppConfig, Settings
from agentic_graphrag.core.ports.stores import ChunkRecord, DocumentRecord
from agentic_graphrag.knowledge.document_lifecycle import DocumentLifecycle
from agentic_graphrag.knowledge.index_config import IngestWorkerConfig
from agentic_graphrag.knowledge.ingest_worker import IngestWorker
from agentic_graphrag.stores.factory import create_offline_bundle


@pytest.fixture
def exported_document(tmp_path, monkeypatch):
    monkeypatch.setenv("AGR_RUNTIME_DIR", str(tmp_path / "runtime"))
    cfg = AppConfig()
    cfg.paths.indexes_dir = str(tmp_path / "indexes")
    settings = Settings(_env_file=None, AGR_PERSIST_LOCAL_STORES=True)

    def open_bundle():
        return create_offline_bundle(cfg=cfg, settings=settings)

    bundle = open_bundle()
    lifecycle = DocumentLifecycle(bundle.docs, vector=bundle.vector, fulltext=bundle.fulltext)
    row = lifecycle.accept(
        DocumentRecord("", "CLI", "obsolete content", tenant_id="a", source_uri="file:///cli.txt")
    )
    exported = ChunkRecord(
        "exported", row["doc_id"], "obsolete content", 0, tenant_id="a", embedding=[1.0, 0.0]
    )
    _index_bm25([exported], cfg)
    _persist_memory_vectors([exported], cfg)
    bundle.close()
    return open_bundle, row["doc_id"]


def test_replacement_discards_exports_until_new_version_is_indexed(exported_document):
    open_bundle, doc_id = exported_document
    bundle = open_bundle()
    assert bundle.vector.search([1.0, 0.0], tenant_id="a")
    assert bundle.fulltext.search("obsolete", tenant_id="a")
    lifecycle = DocumentLifecycle(bundle.docs, vector=bundle.vector, fulltext=bundle.fulltext)
    row = lifecycle.accept(
        DocumentRecord(
            "", "CLI", "replacement content", tenant_id="a", source_uri="file:///cli.txt"
        )
    )
    assert row["doc_id"] == doc_id
    assert row["version"] == "2"
    pending = bundle.docs.get(doc_id, tenant_id="a")
    assert pending.chunks == []
    bundle.close()

    restarted = open_bundle()
    assert restarted.docs.get(doc_id, tenant_id="a") == pending
    hits = (
        restarted.vector.search([1.0, 0.0], tenant_id="a"),
        restarted.fulltext.search("obsolete", tenant_id="a"),
    )
    assert hits == ([], [])
    worker = IngestWorker(
        doc_store=restarted.docs,
        vector_store=restarted.vector,
        fulltext_store=restarted.fulltext,
        embed_many=lambda texts: [[0.0, 1.0] for _ in texts],
        config=IngestWorkerConfig(),
    )
    assert worker.process_doc(doc_id, tenant_id="a").error is None
    restarted.close()

    indexed = open_bundle()
    assert indexed.fulltext.search("obsolete", tenant_id="a") == []
    assert indexed.fulltext.search("replacement", tenant_id="a")[0][0].text.endswith(
        "replacement content"
    )
    assert indexed.vector.search([0.0, 1.0], tenant_id="a")[0][0].text.endswith(
        "replacement content"
    )
    indexed.close()


@pytest.mark.parametrize(
    "metadata",
    [{"chunks_initialized": True}, {"index_complete": False, "index_error": "chunking failed"}],
)
def test_pending_worker_stages_discard_exports_without_updating_generations(
    exported_document, metadata
):
    open_bundle, doc_id = exported_document
    bundle = open_bundle()
    pending = bundle.docs.get(doc_id, tenant_id="a")
    pending.metadata.update(metadata)
    pending.metadata["index_generations"] = {
        "embedded": "old-vector",
        "fulltext_indexed": "old-text",
    }
    bundle.docs.save(pending)
    bundle.close()

    restarted = open_bundle()
    assert restarted.docs.get(doc_id, tenant_id="a") == pending
    hits = (
        restarted.vector.search([1.0, 0.0], tenant_id="a"),
        restarted.fulltext.search("obsolete", tenant_id="a"),
    )
    assert hits == ([], [])
    restarted.close()
