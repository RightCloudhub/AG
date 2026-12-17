"""Convert to Deep: validation, idempotency and parent/child linkage (plan L-09)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agentic_graphrag.app.contracts import QueryRequest
from agentic_graphrag.app.conversion_store import (
    ClaimOutcome,
    ConversionKey,
    ConversionStore,
)
from agentic_graphrag.app.errors import ApiError
from agentic_graphrag.app.query_entry import open_query_stream
from agentic_graphrag.app.query_service import QueryService
from agentic_graphrag.core.enums import QueryRoute, StreamEvent
from agentic_graphrag.core.reasoning import QueryStatus, ReasoningChain

QUESTION = "Who is the CEO of Apex Holdings?"
TENANT = "alpha"
KEY = ConversionKey(TENANT, "u", "key-1")


@pytest.fixture
def service(tmp_path: Path) -> Iterator[QueryService]:
    svc = QueryService.create_offline()
    svc.enable_cache = False
    svc.conversions = ConversionStore(tmp_path / "conversions.sqlite3")
    yield svc
    svc.close()


def _fast_source(svc: QueryService, *, tenant: str = TENANT, **overrides: Any) -> str:
    chain = ReasoningChain(
        question=overrides.pop("question", QUESTION),
        route=overrides.pop("route", QueryRoute.FAST_PATH),
        status=overrides.pop("status", QueryStatus.ANSWERED),
        answer="Elena Varga",
        metadata={"tenant_id": tenant},
    )
    assert svc.audit_store is not None
    svc.audit_store.save(chain)
    return chain.query_id


def _convert(svc: QueryService, source: str, *, key: str | None = "k1", **fields: Any) -> Any:
    req = QueryRequest(
        question=fields.pop("question", QUESTION), mode="deep", source_query_id=source, **fields
    )
    return svc.run_query(req, tenant_id=TENANT, user_id="u", idempotency_key=key)


def test_conversion_runs_deep_and_links_to_its_source(service) -> None:
    source = _fast_source(service)
    result = _convert(service, source)
    assert result.route == QueryRoute.AGENTIC
    assert result.metadata["conversion"] == {"source_query_id": source, "verified": True}
    audited = service.audit_store.get_for_tenant(result.query_id, TENANT)
    assert audited["metadata"]["conversion"]["source_query_id"] == source


def test_retry_returns_the_stored_result_without_new_spend(service, monkeypatch) -> None:
    from agentic_graphrag.app import query_entry

    source = _fast_source(service)
    first = _convert(service, source)

    def explode(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("a completed conversion must not run again")

    monkeypatch.setattr(query_entry, "run_execution", explode)
    assert _convert(service, source).query_id == first.query_id
    req = QueryRequest(question=QUESTION, mode="deep", source_query_id=source)
    events, _deadline = open_query_stream(
        service, req, tenant_id=TENANT, user_id="u", idempotency_key="k1"
    )
    frames = list(events)
    assert [name for name, _ in frames] == [StreamEvent.THINKING, StreamEvent.ANSWER]
    assert frames[-1][1]["query_id"] == first.query_id


def test_changed_payload_with_the_same_key_conflicts(service) -> None:
    source = _fast_source(service)
    other = _fast_source(service)
    _convert(service, source)
    with pytest.raises(ApiError) as raised:
        _convert(service, other)
    assert raised.value.status_code == 409


@pytest.mark.parametrize("change", ["timeout", "policy"])
def test_changed_execution_policy_with_the_same_key_conflicts(service, change) -> None:
    source = _fast_source(service)
    _convert(service, source, timeout_ms=5000)
    if change == "policy":
        service.cfg.query_tiers.policy_version += "-changed"
    with pytest.raises(ApiError) as raised:
        _convert(service, source, timeout_ms=4000 if change == "timeout" else 5000)
    assert raised.value.status_code == 409


def test_in_progress_retry_returns_conflict_with_the_child_id(service) -> None:
    store = service.conversions
    source = _fast_source(service)
    req = QueryRequest(question=QUESTION, mode="deep", source_query_id=source)
    events, _deadline = open_query_stream(
        service, req, tenant_id=TENANT, user_id="u", idempotency_key="k1"
    )
    assert next(events)[0] == StreamEvent.THINKING
    with pytest.raises(ApiError) as raised:
        _convert(service, source)
    assert raised.value.status_code == 409
    assert raised.value.details["state"] == ClaimOutcome.IN_PROGRESS.value
    assert raised.value.details["child_query_id"]
    events.close()
    assert store is service.conversions


def test_disconnected_stream_fails_without_a_silent_rerun(service) -> None:
    source = _fast_source(service)
    req = QueryRequest(question=QUESTION, mode="deep", source_query_id=source)
    events, _deadline = open_query_stream(
        service, req, tenant_id=TENANT, user_id="u", idempotency_key="k1"
    )
    next(events)
    events.close()
    with pytest.raises(ApiError) as raised:
        _convert(service, source)
    assert raised.value.details["state"] == ClaimOutcome.FAILED.value
    assert _convert(service, source, key="k2").route == QueryRoute.AGENTIC


def test_run_left_by_an_earlier_process_is_failed_not_retried(tmp_path) -> None:
    path = tmp_path / "conversions.sqlite3"
    assert ConversionStore(path).claim(KEY, "h", "child").outcome is ClaimOutcome.STARTED
    restarted = ConversionStore(path)
    claim = restarted.claim(KEY, "h", "other")
    assert (claim.outcome, claim.child_query_id) == (ClaimOutcome.FAILED, "child")


def test_completed_result_survives_a_restart(tmp_path) -> None:
    path = tmp_path / "conversions.sqlite3"
    store = ConversionStore(path)
    store.claim(KEY, "h", "child")
    store.complete(KEY, {"query_id": "child"})
    claim = ConversionStore(path).claim(KEY, "h", "other")
    assert claim.outcome is ClaimOutcome.COMPLETED
    assert claim.result == {"query_id": "child"}


def test_expired_terminal_rows_are_pruned_but_running_rows_stay(tmp_path) -> None:
    store = ConversionStore(tmp_path / "c.sqlite3", ttl_hours=-1.0)
    running = ConversionKey(TENANT, "u", "running")
    store.claim(running, "h", "child-running")
    store.claim(KEY, "h", "child-done")
    store.fail(KEY)
    assert store.claim(KEY, "h", "fresh").outcome is ClaimOutcome.STARTED
    assert store.claim(running, "h", "fresh").outcome is ClaimOutcome.IN_PROGRESS


@pytest.mark.parametrize("kind", ["missing", "cross_tenant"])
def test_invisible_sources_share_one_404(service, kind) -> None:
    source = "no-such-query" if kind == "missing" else _fast_source(service, tenant="beta")
    with pytest.raises(ApiError) as raised:
        _convert(service, source)
    assert raised.value.status_code == 404
    assert raised.value.message == "Source query not found"


def test_missing_audit_store_behaves_like_a_missing_source(service) -> None:
    source = _fast_source(service)
    service.audit_store = None
    with pytest.raises(ApiError) as raised:
        _convert(service, source)
    assert raised.value.status_code == 404


@pytest.mark.parametrize(
    "overrides",
    [
        {"route": QueryRoute.AGENTIC},
        {"status": QueryStatus.NO_ANSWER},
        {"question": "Who founded Apex Holdings?"},
    ],
)
def test_source_must_be_a_completed_fast_answer_to_the_same_question(service, overrides) -> None:
    source = _fast_source(service, **overrides)
    with pytest.raises(ApiError) as raised:
        _convert(service, source)
    assert raised.value.status_code == 422


def test_idempotency_key_is_required(service) -> None:
    with pytest.raises(ApiError) as raised:
        _convert(service, _fast_source(service), key=None)
    assert raised.value.status_code == 422


def test_conversion_never_reads_the_answer_cache(tmp_path) -> None:
    svc = QueryService.create_offline()
    svc.conversions = ConversionStore(tmp_path / "conversions.sqlite3")
    try:
        deep = QueryRequest(question=QUESTION, mode="deep")
        svc.run_query(deep, tenant_id="default", user_id="u")
        assert svc.run_query(deep, tenant_id="default", user_id="u").metadata.get("cache_hit")
        source = _fast_source(svc, tenant="default")
        req = QueryRequest(question=QUESTION, mode="deep", source_query_id=source)
        result = svc.run_query(req, tenant_id="default", user_id="u", idempotency_key="k")
        assert not result.metadata.get("cache_hit")
    finally:
        svc.close()


def test_evidence_is_reused_only_on_the_same_index_generation(service) -> None:
    from agentic_graphrag.app.conversion import begin_conversion
    from agentic_graphrag.app.query_exec import current_generation

    generation = current_generation(service, TENANT)
    chain = ReasoningChain(
        question=QUESTION,
        route=QueryRoute.FAST_PATH,
        status=QueryStatus.ANSWERED,
        metadata={
            "tenant_id": TENANT,
            "execution": {"index_generation": generation},
            "evidence": [
                {
                    "id": "e1",
                    "content": "kept",
                    "source": "fulltext_chunk",
                    "score": 1.0,
                    "citations": [
                        {"doc_id": "seed", "chunk_id": "e1", "doc_version": 1, "chunk_revision": 1}
                    ],
                },
                {"id": "e2", "content": "cut", "source": "vector_chunk", "truncated": True},
                {"id": "e3", "content": "no provenance", "source": "fulltext_chunk"},
                {"id": "e4", "content": "empty provenance", "citations": []},
                {"id": "e5", "content": "unversioned", "citations": [{"doc_id": "seed"}]},
            ],
        },
    )
    service.audit_store.save(chain)
    req = QueryRequest(question=QUESTION, mode="deep", source_query_id=chain.query_id)
    ticket = begin_conversion(service, req, tenant_id=TENANT, user_id="u", idempotency_key="a")
    assert [c.id for c in ticket.seed_evidence] == ["e1"]
    service.retrieval_cache.on_index_update()
    ticket = begin_conversion(service, req, tenant_id=TENANT, user_id="u", idempotency_key="b")
    assert ticket.seed_evidence == ()
