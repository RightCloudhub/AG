"""Local Web stores survive restarts without repeating extraction or embedding."""

from dataclasses import replace

import pytest
from test_knowledge_scope_stores import populate

from agentic_graphrag.bootstrap import build_stores, resolve_runtime_profile
from agentic_graphrag.cli.index_cmd import _index_bm25, _persist_memory_vectors
from agentic_graphrag.config import AppConfig, Settings
from agentic_graphrag.core.knowledge import KnowledgeScope
from agentic_graphrag.core.ports.stores import ChunkRecord, DocumentRecord, EntityRecord
from agentic_graphrag.knowledge.document_lifecycle import DocumentLifecycle
from agentic_graphrag.stores.factory import create_offline_bundle
from agentic_graphrag.stores.local_graph import LocalGraphStore
from agentic_graphrag.stores.scoped_bundle import scope_bundle


@pytest.fixture
def open_bundle(tmp_path, monkeypatch):
    monkeypatch.setenv("AGR_RUNTIME_DIR", str(tmp_path))
    settings = Settings(_env_file=None, AGR_PERSIST_LOCAL_STORES=True)

    def open_store():
        return create_offline_bundle(
            cfg=AppConfig(), settings=settings, load_bm25=False, load_embeddings=False
        )

    return open_store


def test_restart_recovers_all_stores_and_scopes_before_close(open_bundle):
    original = open_bundle()
    scopes = [KnowledgeScope(tenant_id=t, kb_id=k) for t in ("a", "b") for k in ("default", "kb")]
    for scope in scopes:
        populate(
            scope_bundle(original, scope), scope, content=f"saved {scope.tenant_id} {scope.kb_id}"
        )
    # No shutdown hook: successful writes must already be durable.
    restored = open_bundle()
    for scope in scopes:
        view = scope_bundle(restored, scope)
        assert view.docs.get("doc").content == f"saved {scope.tenant_id} {scope.kb_id}"
        assert view.fulltext.search("saved")[0][0].doc_id == "doc"
        assert view.vector.search([1.0, 0.0])[0][0].doc_id == "doc"
        assert view.graph.counts()["nodes"] == 2
        assert view.graph.neighbors("Alice")[0][1].name == "Baker"
        assert view.graph.index_generation == scope_bundle(original, scope).graph.index_generation
    original.close()
    restored.close()


def test_deleted_document_and_its_indexes_stay_deleted(open_bundle):
    original = open_bundle()
    scope = KnowledgeScope(tenant_id="a")
    view = scope_bundle(original, scope)
    populate(view, scope)
    DocumentLifecycle(
        view.docs, vector=view.vector, fulltext=view.fulltext, graph=view.graph
    ).delete("doc", tenant_id="a")
    original.close()
    restored = open_bundle()
    view = scope_bundle(restored, scope)
    assert view.docs.list_ids() == []
    assert view.fulltext.search("shared") == []
    assert view.vector.search([1.0, 0.0]) == []
    assert view.graph.list_relations() == []
    restored.close()


def test_eval_does_not_load_or_write_local_state(open_bundle):
    original = open_bundle()
    scope = KnowledgeScope(tenant_id="a")
    populate(scope_bundle(original, scope), scope)
    original.close()
    rp = resolve_runtime_profile({"AGR_PROFILE": "eval"})
    evaluation = build_stores(
        rp, cfg=AppConfig(), settings=Settings(_env_file=None, AGR_PERSIST_LOCAL_STORES=True)
    )
    assert evaluation.graph.counts()["nodes"] == 0
    assert evaluation.fulltext.search("shared") == []
    assert evaluation.vector.search([1.0, 0.0]) == []
    evaluation.close()


def test_graph_mutations_persist_and_failed_save_rolls_back(tmp_path, monkeypatch):
    path = tmp_path / "graph.json"
    graph = LocalGraphStore(path)
    graph.upsert_entities([EntityRecord(id="a", name="Alice", type="Person", tenant_id="a")])
    before = path.read_bytes()

    def fail_replace(*args):
        raise OSError("disk failure")

    with monkeypatch.context() as patch:
        patch.setattr("agentic_graphrag.stores.local_graph.os.replace", fail_replace)
        with pytest.raises(OSError, match="disk failure"):
            graph.delete_entity("a", tenant_id="a")
    assert graph.counts()["nodes"] == 1
    assert path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["graph.json", "graph.lock"]
    graph.delete_entity("a", tenant_id="a")
    assert LocalGraphStore(path).counts()["nodes"] == 0
    graph.upsert_entities([EntityRecord(id="b", name="Bob", type="Person")])
    generation = graph.index_generation
    graph.clear()
    reopened = LocalGraphStore(path)
    assert reopened.counts()["nodes"] == 0
    assert reopened.index_generation != generation


def test_corrupt_graph_is_not_silently_replaced_by_empty_store(tmp_path):
    path = tmp_path / "graph.json"
    path.write_text("corrupt", encoding="utf-8")
    with pytest.raises(ValueError):
        LocalGraphStore(path)
    assert path.read_text(encoding="utf-8") == "corrupt"


def test_pending_delete_does_not_restore_document_indexes(open_bundle):
    bundle = open_bundle()
    scope = KnowledgeScope(tenant_id="a")
    bound = scope_bundle(bundle, scope)
    doc = populate(bound, scope)
    doc.metadata["lifecycle"] = "deleting"
    bound.docs.save(doc)
    bundle.close()
    restored = open_bundle()
    bound = scope_bundle(restored, scope)
    assert bound.fulltext.search("shared") == []
    assert bound.vector.search([1.0, 0.0]) == []
    assert bound.graph.list_relations() == []
    restored.close()


def test_explicit_opt_out_keeps_ephemeral_indexes(open_bundle):
    bundle = open_bundle()
    scope = KnowledgeScope(tenant_id="a")
    populate(scope_bundle(bundle, scope), scope)
    bundle.close()
    ephemeral = create_offline_bundle(
        settings=Settings(_env_file=None, AGR_PERSIST_LOCAL_STORES=False),
        load_bm25=False,
        load_embeddings=False,
    )
    assert ephemeral.graph.counts()["nodes"] == 0
    assert ephemeral.vector.search([1.0, 0.0]) == []
    assert ephemeral.fulltext.search("shared") == []
    ephemeral.close()


def test_graph_rewiring_and_relation_deletion_survive_restart(open_bundle):
    bundle = open_bundle()
    scope = KnowledgeScope(tenant_id="a", kb_id="kb")
    graph = scope_bundle(bundle, scope).graph
    populate(scope_bundle(bundle, scope), scope)
    graph.rewire_entity("a", "b", keep_name="Baker", tenant_id="a")
    bundle.close()
    restarted = open_bundle()
    graph = scope_bundle(restarted, scope).graph
    assert graph.list_relations()[0].head_id == "b"
    assert graph.delete_relation("r", tenant_id="a")
    restarted.close()
    final = open_bundle()
    assert scope_bundle(final, scope).graph.list_relations() == []
    final.close()


def test_replaced_document_does_not_restore_previous_version(open_bundle):
    from agentic_graphrag.core.ports.stores import DocumentRecord
    from agentic_graphrag.knowledge.index_config import IngestWorkerConfig
    from agentic_graphrag.knowledge.ingest_worker import IngestWorker

    bundle = open_bundle()
    scope = KnowledgeScope(tenant_id="a")
    bound = scope_bundle(bundle, scope)
    original = populate(bound, scope)
    row = DocumentLifecycle(
        bound.docs, vector=bound.vector, fulltext=bound.fulltext, graph=bound.graph
    ).accept(
        DocumentRecord(
            "", "replacement", "replacement only", source_uri=original.source_uri, tenant_id="a"
        )
    )
    worker = IngestWorker(
        doc_store=bound.docs,
        vector_store=bound.vector,
        fulltext_store=bound.fulltext,
        embed_many=lambda texts: [[0.0, 1.0] for _ in texts],
        config=IngestWorkerConfig(),
    )
    assert worker.process_doc(row["doc_id"], tenant_id="a").error is None
    bundle.close()
    reopened = open_bundle()
    restored = scope_bundle(reopened, scope)
    assert restored.docs.get("doc").version == 2
    assert restored.fulltext.search("shared") == []
    assert restored.fulltext.search("replacement")[0][0].text.endswith("replacement only")
    assert restored.vector.search([0.0, 1.0])[0][0].text.endswith("replacement only")
    assert restored.graph.list_relations() == []
    reopened.close()


@pytest.mark.parametrize("stage", ["none", "embedded", "fulltext_indexed", "both"])
@pytest.mark.parametrize("deleted", [False, True])
def test_exports_are_replaced_only_by_checkpointed_stages(tmp_path, monkeypatch, stage, deleted):
    monkeypatch.setenv("AGR_RUNTIME_DIR", str(tmp_path / "runtime"))
    cfg = AppConfig()
    cfg.paths.indexes_dir = str(tmp_path / "indexes")
    settings = Settings(_env_file=None, AGR_PERSIST_LOCAL_STORES=True)
    exported = ChunkRecord(
        "exported", "cli-doc", "exported content", 0, tenant_id="a", embedding=[1.0, 0.0]
    )
    _index_bm25([exported], cfg)
    _persist_memory_vectors([exported], cfg)
    bundle = create_offline_bundle(cfg=cfg, settings=settings)
    assert bundle.vector.search([1.0, 0.0], tenant_id="a")
    assert bundle.fulltext.search("content", tenant_id="a")
    checkpoint = replace(
        exported,
        chunk_id="checkpoint",
        text="checkpoint content",
        embedded=stage in ("embedded", "both"),
        fulltext_indexed=stage in ("fulltext_indexed", "both"),
    )
    recorded = {"embedded": "old-vector", "fulltext_indexed": "old-fulltext"}
    metadata = {"index_generations": recorded.copy()}
    if deleted:
        metadata["lifecycle"] = "deleting"
    bundle.docs.save(
        DocumentRecord("cli-doc", "CLI", "content", metadata, tenant_id="a", chunks=[checkpoint])
    )
    bundle.close()

    restarted = create_offline_bundle(cfg=cfg, settings=settings)
    generations = restarted.docs.get("cli-doc", tenant_id="a").metadata["index_generations"]
    hits = {
        "embedded": restarted.vector.search([1.0, 0.0], tenant_id="a"),
        "fulltext_indexed": restarted.fulltext.search("content", tenant_id="a"),
    }
    for index_stage, results in hits.items():
        authoritative = not deleted and stage in (index_stage, "both")
        expected = "checkpoint" if authoritative else "exported"
        assert [c.chunk_id for c, _ in results] == ([] if deleted else [expected])
        if authoritative:
            assert generations[index_stage] != recorded[index_stage]
        else:
            assert generations[index_stage] == recorded[index_stage]
    restarted.close()
