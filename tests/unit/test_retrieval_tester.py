"""Retrieval tester: production stages, read-only, role-gated (plan R-01…R-03)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agentic_graphrag.agent.retrieval_run import RetrievalSpec, run_retrieval
from agentic_graphrag.api.app import create_app
from agentic_graphrag.app.query_service import QueryService
from agentic_graphrag.app.retrieval_test import RetrievalTestRequest, run_retrieval_test
from agentic_graphrag.app.wiring import build_executor_for_service
from agentic_graphrag.core.evidence import Candidate
from agentic_graphrag.core.ports.stores import ChunkRecord
from agentic_graphrag.retrieval.fusion import fuse_candidates
from agentic_graphrag.retrieval.rerankers import LexicalReranker
from agentic_graphrag.retrieval.snapshot import STATUS_FAILED, STATUS_SKIPPED, STATUS_UNAVAILABLE

QUESTION = "Who is the CEO of Apex Holdings?"


@pytest.fixture
def service() -> Iterator[QueryService]:
    svc = QueryService.create_offline()
    svc.bundle.fulltext.index(
        [
            ChunkRecord("c1", "d1", "The CEO of Apex Holdings is Elena Varga.", 0, tenant_id="t"),
            ChunkRecord("c2", "d1", "Apex Holdings is based in Singapore.", 1, tenant_id="t"),
            ChunkRecord("c3", "d2", "Other tenant CEO text for Apex.", 0, tenant_id="other"),
        ]
    )
    yield svc
    svc.close()


def _executor(svc: QueryService, **overrides: Any) -> Any:
    return build_executor_for_service(
        bundle=svc.bundle,
        cfg=svc.cfg,
        settings=svc.settings,
        allow_llm=False,
        known_entities=svc.known_entities,
        retrieval_cache=None,
        enable_cache=False,
        **overrides,
    )


def test_stages_use_one_based_ranks_and_keep_scores_separate(service) -> None:
    body = run_retrieval_test(
        service,
        RetrievalTestRequest(question=QUESTION, channels=["fulltext"], rerank="lexical"),
        tenant_id="t",
    )
    (channel,) = body["channels"]
    assert [hit["rank"] for hit in channel["hits"]] == [1, 2]
    assert {hit["chunk_id"] for hit in channel["hits"]} == {"c1", "c2"}
    first = body["rrf"][0]
    assert first["rank"] == 1 and first["contributions"][0]["rank"] == 1
    assert first["contributions"][0]["channel"] == "fulltext"
    rerank = body["rerank"]
    assert rerank["kind"] == "lexical" and rerank["applied"] is True
    row = rerank["results"][0]
    assert row["input_rank"] in (1, 2)
    assert row["rerank_score"] is not None
    assert row["rerank_score"] != first["rrf_score"]


def test_without_reranker_scores_stay_unknown_not_relabeled(service) -> None:
    body = run_retrieval_test(
        service,
        RetrievalTestRequest(question=QUESTION, channels=["fulltext"], rerank="none"),
        tenant_id="t",
    )
    assert body["rerank"]["applied"] is False
    assert all(row["rerank_score"] is None for row in body["rerank"]["results"])


def test_offline_semantic_vector_is_unavailable_and_never_searched(service, monkeypatch) -> None:
    def unexpected_search(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("Hash-vector fixtures must not appear as semantic retrieval")

    monkeypatch.setattr(service.bundle.vector, "search", unexpected_search)
    body = run_retrieval_test(service, RetrievalTestRequest(question=QUESTION), tenant_id="t")
    vector = next(channel for channel in body["channels"] if channel["channel"] == "vector")
    assert vector["status"] == STATUS_UNAVAILABLE
    assert vector["hits"] == []
    assert body["unavailable_channels"] == ["vector"]
    assert any(channel["hits"] for channel in body["channels"])
    assert all(
        origin["channel"] != "vector" for row in body["rrf"] for origin in row["contributions"]
    )


def test_stages_match_production_fusion(service) -> None:
    executor = _executor(service)
    snapshot = run_retrieval(
        executor,
        RetrievalSpec(
            query=QUESTION,
            channels=("fulltext",),
            reranker=LexicalReranker(),
            rerank_kind="lexical",
            final_k=5,
        ),
        tenant_id="t",
    )
    hits = [run.hits for run in snapshot.channels if run.hits]
    production = fuse_candidates(
        *hits, query=QUESTION, k=snapshot.rrf_k, limit=5, reranker=LexicalReranker()
    )
    assert [c.id for c in snapshot.final] == [c.id for c in production]


def test_mutating_reranker_preserves_raw_and_fused_snapshot(service) -> None:
    class MutatingReranker:
        def rerank(self, query: str, candidates: list[Candidate]) -> list[Candidate]:
            del query
            candidates.reverse()
            for candidate in candidates:
                candidate.score = 999
                candidate.metadata["rerank_score"] = 999
                candidate.citations[0].chunk_id = "mutated"
            return candidates

    snapshot = run_retrieval(
        _executor(service),
        RetrievalSpec(query=QUESTION, channels=("fulltext",), reranker=MutatingReranker()),
        tenant_id="t",
    )
    raw = snapshot.channel("fulltext").hits
    assert [c.id for c in snapshot.fused] == [c.id for c in raw]
    assert [c.id for c in snapshot.reranked] == [c.id for c in reversed(snapshot.fused)]
    assert all(c.score < 999 for c in [*raw, *snapshot.fused])
    assert all(c.citations[0].chunk_id != "mutated" for c in [*raw, *snapshot.fused])
    assert all(c.metadata.get("rerank_score") is None for c in snapshot.fused)


def test_tenant_isolation(service) -> None:
    body = run_retrieval_test(
        service, RetrievalTestRequest(question=QUESTION, channels=["fulltext"]), tenant_id="other"
    )
    assert [hit["chunk_id"] for hit in body["channels"][0]["hits"]] == ["c3"]


def test_failed_channel_degrades_and_others_survive(service, monkeypatch) -> None:
    executor = _executor(service)

    def boom(*_args: Any, **_kwargs: Any) -> list[Candidate]:
        raise OSError("index unreadable")

    monkeypatch.setattr(executor.vector, "search", boom)
    snapshot = run_retrieval(executor, RetrievalSpec(query=QUESTION), tenant_id="t")
    assert snapshot.channel("vector").status == STATUS_FAILED
    assert snapshot.channel("vector").error == "OSError"
    assert snapshot.channel("fulltext").hits
    assert snapshot.unavailable_channels() == ["vector"]


def test_graph_without_anchors_is_skipped_and_anchor_override_applies(service) -> None:
    executor = _executor(service)
    spec = RetrievalSpec(query="nothing named here", channels=("graph",))
    assert run_retrieval(executor, spec).channel("graph").status == STATUS_SKIPPED
    anchored = RetrievalSpec(
        query="anything", channels=("graph",), graph_anchors=("Apex Holdings",)
    )
    assert run_retrieval(executor, anchored).channel("graph").hits


def test_visibility_filter_hides_hits_before_fusion(service) -> None:
    executor = _executor(service)

    def hide_c1(hits: list[Candidate]) -> list[Candidate]:
        return [h for h in hits if all(c.chunk_id != "c1" for c in h.citations)]

    snapshot = run_retrieval(
        executor,
        RetrievalSpec(query=QUESTION, channels=("fulltext",)),
        tenant_id="t",
        visibility=hide_c1,
    )
    assert snapshot.hidden_by_visibility == 1
    assert all(c.citations[0].chunk_id != "c1" for c in snapshot.fused)


def test_reranker_fallback_is_reported_not_counted_as_applied(service) -> None:
    class Fallback:
        def rerank(self, query: str, candidates: list[Candidate]) -> list[Candidate]:
            del query
            return [
                c.model_copy(update={"metadata": {**c.metadata, "rerank_fallback": "Timeout"}})
                for c in candidates
            ]

    snapshot = run_retrieval(
        _executor(service),
        RetrievalSpec(
            query=QUESTION, channels=("fulltext",), reranker=Fallback(), rerank_kind="http"
        ),
        tenant_id="t",
    )
    assert snapshot.rerank.applied is False
    assert snapshot.rerank.fallback == "Timeout"


def test_tester_never_generates_or_touches_the_cache(service, monkeypatch) -> None:
    def explode(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("the tester must not call generation or the cache")

    monkeypatch.setattr("agentic_graphrag.generation.answer.generate_answer", explode)
    monkeypatch.setattr(service.retrieval_cache, "set_retrieval", explode)
    monkeypatch.setattr(service.retrieval_cache, "get_retrieval", explode)
    body = run_retrieval_test(service, RetrievalTestRequest(question=QUESTION), tenant_id="t")
    assert body["cache_state"] == "bypass"


def _client(monkeypatch: pytest.MonkeyPatch, keys: str) -> TestClient:
    monkeypatch.setenv("AGR_REQUIRE_AUTH", "1")
    monkeypatch.setenv("AGR_API_KEYS", keys)
    return TestClient(create_app())


def test_endpoint_requires_operator_or_admin(monkeypatch) -> None:
    keys = "t:reader-key:reader,t:operator-key:operator"
    with _client(monkeypatch, keys) as client:
        body = {"question": QUESTION}
        denied = client.post("/v1/retrieval/test", json=body, headers={"X-API-Key": "reader-key"})
        allowed = client.post(
            "/v1/retrieval/test", json=body, headers={"X-API-Key": "operator-key"}
        )
    assert denied.status_code == 403
    assert allowed.status_code == 200
    data = allowed.json()["data"]
    assert {c["channel"] for c in data["channels"]} == {"vector", "fulltext", "graph"}


def test_bounds_are_validated(monkeypatch) -> None:
    with _client(monkeypatch, "t:operator-key:operator") as client:
        response = client.post(
            "/v1/retrieval/test",
            json={"question": QUESTION, "top_k": 10_000},
            headers={"X-API-Key": "operator-key"},
        )
    assert response.status_code == 422
