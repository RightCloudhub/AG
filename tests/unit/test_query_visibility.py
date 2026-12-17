"""Document mutations fence live retrieval, cached answers and final query release."""

from dataclasses import replace

import pytest
from docops_support import make_env

from agentic_graphrag.agent.loop_stream_events import EVENT_FINAL_CHAIN
from agentic_graphrag.app import query_run, query_stream
from agentic_graphrag.app.contracts import QueryRequest
from agentic_graphrag.app.query_exec import current_generation
from agentic_graphrag.app.query_service import QueryService
from agentic_graphrag.app.retrieval_test import RetrievalTestRequest, run_retrieval_test
from agentic_graphrag.app.wiring import build_executor_for_service
from agentic_graphrag.config import Settings, get_config
from agentic_graphrag.core.ports.stores import EntityRecord, RelationRecord
from agentic_graphrag.core.reasoning import Claim, QueryStatus, ReasoningChain
from agentic_graphrag.retrieval.cache import RetrievalCache
from agentic_graphrag.retrieval.graph import GraphRetriever
from agentic_graphrag.stores.chunk_visibility import chunk_visibility_for
from agentic_graphrag.stores.doc_store import FileDocStore
from agentic_graphrag.stores.factory import GraphBackend, StoreBundle, VectorBackend


def service_for(env):
    bundle = StoreBundle(
        env.graph,
        env.vector,
        env.fulltext,
        env.docs,
        GraphBackend.MEMORY,
        VectorBackend.MEMORY,
        visibility=chunk_visibility_for(env.docs),
    )
    return QueryService(
        cfg=get_config().model_copy(deep=True),
        settings=Settings(),
        bundle=bundle,
        known_entities=["Acme", "Widget", "Beta", "Gadget"],
        retrieval_cache=RetrievalCache(),
    )


def executor_for(svc):
    return build_executor_for_service(
        bundle=svc.bundle,
        cfg=svc.cfg,
        settings=svc.settings,
        allow_llm=False,
        known_entities=svc.known_entities,
        retrieval_cache=svc.retrieval_cache,
        enable_cache=True,
        tenant_id="alpha",
    )


def test_disabled_and_obsolete_chunks_disappear_before_index_cleanup(tmp_path):
    env = make_env(tmp_path)
    did = env.upload()
    svc = service_for(env)
    cid = env.docs.get(did, tenant_id="alpha").chunks[0].chunk_id
    before = run_retrieval_test(
        svc,
        RetrievalTestRequest(question="Acme Widget", graph_anchors=["Acme"]),
        tenant_id="alpha",
    )
    assert any(h["chunk_id"] == cid for c in before["channels"] for h in c["hits"])
    env.patch(did, 0, key="edit", text="Acme PRODUCES Replacement.")
    # The physical index still contains the original text until the worker catches up.
    assert env.search("Widget")
    after = run_retrieval_test(
        svc,
        RetrievalTestRequest(question="Acme Widget", graph_anchors=["Acme"]),
        tenant_id="alpha",
    )
    assert not any(h["chunk_id"] == cid for c in after["channels"] for h in c["hits"])
    env.worker.run_once()
    env.patch(did, 0, key="disable", enabled=False)
    hits, _ = executor_for(svc).run("Acme Replacement", allow_llm=False, tenant_id="alpha")
    assert not any(c.chunk_id == cid for h in hits for c in h.citations)


def test_graph_cannot_traverse_a_hidden_bridge_but_keeps_other_supports(tmp_path):
    env = make_env(tmp_path)
    did = env.upload()
    chunks = env.docs.get(did, tenant_id="alpha").chunks
    nodes = [EntityRecord(n, n, "Company", tenant_id="alpha") for n in ("A", "B", "C")]
    env.graph.upsert_entities(nodes)
    sources = [
        {"doc_id": did, "chunk_id": c.chunk_id, "doc_version": 1, "revision": 1} for c in chunks
    ]
    relations = [
        RelationRecord("ab", "OWNS", "A", "B", "A", "B", sources=[sources[0]], tenant_id="alpha"),
        RelationRecord("bc", "OWNS", "B", "C", "B", "C", sources=[sources[1]], tenant_id="alpha"),
    ]
    env.graph.upsert_relations(relations)
    graph = executor_for(service_for(env)).graph
    assert graph.paths("A", "C", tenant_id="alpha")
    env.patch(did, 0, key="disable", enabled=False)
    assert not graph.paths("A", "C", tenant_id="alpha")
    assert not graph.neighbors("A", max_hops=2, tenant_id="alpha")
    env.graph.upsert_relations([replace(relations[0], sources=sources)])
    assert graph.paths("A", "C", tenant_id="alpha")


def test_shared_generation_invalidates_a_second_api_cache(tmp_path):
    env = make_env(tmp_path)
    did = env.upload()
    svc = service_for(env)
    other_docs = FileDocStore(tmp_path / "docs")
    svc.bundle.visibility = chunk_visibility_for(other_docs)
    before = current_generation(svc, "alpha")
    env.patch(did, 0, key="disable", enabled=False)
    assert current_generation(svc, "alpha") != before
    svc.retrieval_cache = None
    assert current_generation(svc, "alpha").endswith(":" + str(env.docs.tenant_generation("alpha")))


@pytest.mark.parametrize("stream", [False, True])
def test_mutation_during_synthesis_cannot_release_or_cache_stale_text(
    tmp_path,
    monkeypatch,
    stream,
):
    env = make_env(tmp_path)
    did = env.upload()
    svc = service_for(env)
    req = QueryRequest(question="What does Acme produce?", mode="deep")

    def generated(*_args, **_kwargs):
        env.patch(did, 0, key="disable", enabled=False)
        return ReasoningChain(
            question=req.question,
            answer="Widget",
            status=QueryStatus.ANSWERED,
            claims=[Claim(text="Widget", evidence_ids=["old"])],
        )

    if stream:

        def events(*args, **kwargs):
            yield EVENT_FINAL_CHAIN, generated()

        monkeypatch.setattr(query_stream, "iter_query_progress", events)
        payload = dict(svc.stream_query_events(req, tenant_id="alpha"))["answer"]
    else:
        monkeypatch.setattr(query_run, "_invoke_agent", generated)
        payload = svc.run_query(req, tenant_id="alpha").model_dump(mode="json")
    assert payload["status"] == "no_answer"
    assert "Widget" not in payload["answer"]
    assert payload["claims"] == []
    assert payload["metadata"]["visibility_changed"] is True
    assert svc.retrieval_cache.answers.stats()["size"] == 0


def test_candidate_revisions_and_breadcrumbs_survive_to_the_evidence_catalog(tmp_path):
    from agentic_graphrag.generation.evidence_catalog import _catalog_entry

    env = make_env(tmp_path)
    env.upload()
    executor = executor_for(service_for(env))
    hits = executor.fulltext.search("Widget", tenant_id="alpha")
    entry = _catalog_entry(hits[0])
    assert entry["metadata"]["chunk_revision"] == 1
    assert entry["citations"][0]["doc_id"]
    assert entry["citations"][0]["chunk_revision"] == 1


def test_graph_legacy_seed_sources_remain_usable():
    from agentic_graphrag.stores.memory_graph import InMemoryGraphStore

    graph = InMemoryGraphStore()
    graph.upsert_entities([EntityRecord("a", "A", "Entity"), EntityRecord("b", "B", "Entity")])
    graph.upsert_relations([RelationRecord("r", "OWNS", "a", "b", "A", "B")])
    assert GraphRetriever(graph).neighbors("A")


def test_unpublished_stage_and_obsolete_stage_generation_are_hidden(tmp_path):
    env = make_env(tmp_path)
    did = env.upload()
    svc = service_for(env)
    executor = executor_for(svc)
    doc = env.docs.get(did, tenant_id="alpha")
    chunk = doc.chunks[0]
    before = executor.fulltext.search("Widget", tenant_id="alpha")
    assert executor.visible(before, "alpha")
    chunk.fulltext_indexed = False
    env.docs.save_chunks(doc, [chunk])
    assert not executor.visible(before, "alpha")
    chunk.fulltext_indexed = True
    chunk.stages["fulltext"]["generation"] += 1
    env.docs.save_chunks(doc, [chunk])
    assert not executor.visible(before, "alpha")


def test_mutation_before_synthesis_never_calls_generator(tmp_path):
    from agentic_graphrag.app.query_exec import start_execution
    from agentic_graphrag.app.query_visibility import query_scope
    from agentic_graphrag.core.evidence_scope import evidence_scope
    from agentic_graphrag.generation.answer import generate_answer
    from agentic_graphrag.llm.provider import MockLLMProvider

    env = make_env(tmp_path)
    did = env.upload()
    svc = service_for(env)
    execution = start_execution(
        svc, QueryRequest(question="What does Acme produce?"), tenant_id="alpha", user_id="u"
    )
    evidence = executor_for(svc).fulltext.search("Widget", tenant_id="alpha")
    env.patch(did, 0, key="disable", enabled=False)
    llm = MockLLMProvider()
    with evidence_scope(query_scope(svc, execution)):
        chain = generate_answer(ReasoningChain(question=execution.req.question), evidence, llm)
    assert chain.status == QueryStatus.NO_ANSWER
    assert llm.calls == []


def test_cache_write_after_mutation_keeps_the_original_generation(tmp_path, monkeypatch):
    from agentic_graphrag.app.query_exec import start_execution
    from agentic_graphrag.app.query_settlement import BudgetSettlement

    env = make_env(tmp_path)
    did = env.upload()
    svc = service_for(env)
    req = QueryRequest(question="What does Acme produce?")
    execution = start_execution(svc, req, tenant_id="alpha", user_id="u")
    chain = ReasoningChain(question=req.question, answer="Widget", status=QueryStatus.ANSWERED)
    from agentic_graphrag.app import query_persistence

    monkeypatch.setattr(
        query_persistence,
        "save_chain_audit",
        lambda *_args: env.patch(did, 0, key="disable", enabled=False) or True,
    )
    query_run._persist_and_commit(
        svc, req, chain, execution=execution, settlement=BudgetSettlement(svc, "alpha", "u")
    )
    assert (
        svc.retrieval_cache.get_answer(
            req.question, tenant_id="alpha", user_id="u", policy=execution.policy.cache_key()
        )
        is None
    )
