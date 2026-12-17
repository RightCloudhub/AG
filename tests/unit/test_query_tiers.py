"""Tier policy, Fast Answer and escalation contracts (plan C-01/C-02, L-01…L-03)."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any

import pytest
from pydantic import ValidationError

from agentic_graphrag.agent.options import QueryOptions
from agentic_graphrag.agent.pipeline import iter_query_progress, run_pipeline
from agentic_graphrag.agent.pipeline_tiers import ENGINE_FAST, ENGINE_OFFLINE
from agentic_graphrag.app import query_run, query_stream
from agentic_graphrag.app.contracts import QueryMode, QueryRequest
from agentic_graphrag.app.query_policy import resolve_policy
from agentic_graphrag.app.query_service import QueryService
from agentic_graphrag.app.wiring import build_executor_for_service
from agentic_graphrag.config import get_config
from agentic_graphrag.core.enums import RetrievalTool, StreamEvent
from agentic_graphrag.core.ports.stores import ChunkRecord
from agentic_graphrag.core.reasoning import QueryStatus
from agentic_graphrag.governance.budget import BudgetTracker

QUESTION = "Who is the CEO of Apex Holdings?"
CHUNK_TEXT = "The current CEO of Apex Holdings is Elena Varga."
_EVIDENCE_ID = re.compile(r"^\[([^\]]+)\]", re.MULTILINE)


class ScriptedLLM:
    """Answers with one claim citing the first listed evidence id, and meters the call."""

    supports_entailment = False

    def __init__(self, budget: BudgetTracker, *, cite: str | None = None) -> None:
        self.budget = budget
        self.cite = cite
        self.calls = 0

    def complete(self, messages: list[Any], **_kwargs: Any) -> str:
        self.calls += 1
        self.budget.record_call(10, 5)
        text = "\n".join(m.content for m in messages)
        found = _EVIDENCE_ID.search(text)
        evidence_id = self.cite or (found.group(1) if found else "missing")
        return json.dumps(
            {
                "answer": "Elena Varga",
                "status": "answered",
                "claims": [{"text": CHUNK_TEXT, "evidence_ids": [evidence_id]}],
                # The Deep loop's critic reads the same scripted reply after escalation.
                "action": "sufficient",
            }
        )


@pytest.fixture
def service() -> Iterator[QueryService]:
    svc = QueryService.create_offline()
    svc.bundle.fulltext.clear()
    svc.enable_cache = False
    yield svc
    svc.close()


def _index(svc: QueryService, count: int = 3) -> None:
    svc.bundle.fulltext.index(
        [
            ChunkRecord(
                chunk_id=f"c{i}", doc_id="d1", text=CHUNK_TEXT, index=i, tenant_id="default"
            )
            for i in range(count)
        ]
    )


def _executor(svc: QueryService) -> Any:
    return build_executor_for_service(
        bundle=svc.bundle,
        cfg=svc.cfg,
        settings=svc.settings,
        allow_llm=False,
        known_entities=svc.known_entities,
        retrieval_cache=None,
        enable_cache=False,
        tenant_id="default",
    )


def _options(budget: BudgetTracker, **overrides: Any) -> QueryOptions:
    base: dict[str, Any] = {
        "query_id": "q-1",
        "budget": budget,
        "allow_llm": True,
        "tenant_id": "default",
        "tiers": get_config().query_tiers,
        "fast_preference": True,
        "requested_mode": "fast",
    }
    return QueryOptions(**{**base, **overrides})


@pytest.mark.parametrize(
    ("mode", "force", "enable", "expected"),
    [
        (None, False, True, (True, False, False)),
        (None, False, False, (False, False, False)),
        (None, True, True, (False, True, False)),
        (QueryMode.AUTO, False, True, (True, False, False)),
        (QueryMode.AUTO, False, False, (False, False, False)),
        (QueryMode.FAST, False, False, (True, False, True)),
        (QueryMode.DEEP, False, True, (False, True, False)),
        (QueryMode.DEEP, True, True, (False, True, False)),
    ],
)
def test_mode_table(mode, force, enable, expected) -> None:
    req = QueryRequest(question=QUESTION, mode=mode, force_agentic=force)
    policy = resolve_policy(req, enable_triage=enable, policy_version="v")
    assert (policy.triage, policy.force_deep, policy.fast_preference) == expected


@pytest.mark.parametrize("mode", [QueryMode.AUTO, QueryMode.FAST])
def test_contradictory_preferences_are_rejected(mode) -> None:
    with pytest.raises(ValidationError):
        QueryRequest(question=QUESTION, mode=mode, force_agentic=True)


def test_source_query_id_requires_explicit_deep() -> None:
    with pytest.raises(ValidationError):
        QueryRequest(question=QUESTION, source_query_id="q-0")
    assert QueryRequest(question=QUESTION, mode="deep", source_query_id="q-0").source_query_id


def test_policy_cache_keys_differ_by_behavior_and_engine() -> None:
    fast = QueryRequest(question=QUESTION, mode="fast")
    deep = QueryRequest(question=QUESTION, mode="deep")
    keys = {
        resolve_policy(fast, enable_triage=True, policy_version="v").cache_key(),
        resolve_policy(deep, enable_triage=True, policy_version="v").cache_key(),
        resolve_policy(
            deep, enable_triage=True, policy_version="v", engine_identity="register=1"
        ).cache_key(),
    }
    assert len(keys) == 3


def test_fast_releases_after_one_synthesis_over_both_hybrid_channels(service) -> None:
    _index(service)
    budget = BudgetTracker()
    llm = ScriptedLLM(budget)
    chain = run_pipeline(QUESTION, _executor(service), llm, options=_options(budget))
    execution = chain.metadata["execution"]
    assert chain.status == QueryStatus.ANSWERED
    assert (execution["initial_route"], execution["final_route"]) == ("fast_path", "fast_path")
    assert execution["engine"] == ENGINE_FAST
    assert llm.calls == 1
    tools = {call.tool for step in chain.steps for call in step.tool_calls}
    assert tools == {RetrievalTool.VECTOR_SEARCH, RetrievalTool.FULLTEXT_SEARCH}
    assert chain.metadata["fast_tier"]["rerank"]["kind"] == "lexical"
    assert chain.query_id == "q-1"


def test_unsupported_claim_escalates_without_regenerating(service) -> None:
    _index(service)
    budget = BudgetTracker()
    llm = ScriptedLLM(budget, cite="not-a-retrieved-id")
    events = list(iter_query_progress(QUESTION, _executor(service), llm, options=_options(budget)))
    escalated = [payload for etype, payload in events if etype == StreamEvent.ESCALATED]
    assert len(escalated) == 1
    assert escalated[0]["reason"] == "invalid_claims"
    chain = events[-1][1]
    execution = chain.metadata["execution"]
    assert (execution["initial_route"], execution["final_route"]) == ("fast_path", "agentic")
    assert execution["escalation_reason"] == "invalid_claims"
    assert execution["fast_attempt"]["llm_calls"] == 1
    # Deep keeps the same query identity and the fast attempt's spend.
    assert chain.query_id == "q-1"
    assert budget.llm_calls >= 1
    assert chain.cost.llm_calls >= execution["fast_attempt"]["llm_calls"]


def test_weak_evidence_escalates_before_any_synthesis(service) -> None:
    budget = BudgetTracker()
    llm = ScriptedLLM(budget)
    events = list(
        iter_query_progress(
            QUESTION, _executor(service), None, options=_options(budget, allow_llm=False)
        )
    )
    assert llm.calls == 0
    escalated = next(p for t, p in events if t == StreamEvent.ESCALATED)
    assert escalated["reason"] == "weak_evidence"
    assert escalated["engine"] == ENGINE_OFFLINE


def test_uncertain_rule_routes_deep_and_records_the_reason(service) -> None:
    budget = BudgetTracker()
    chain = run_pipeline(
        "Where is Apex Holdings?",
        _executor(service),
        None,
        options=_options(budget, allow_llm=False),
    )
    triage = chain.metadata["triage"]
    assert triage["route"] == "agentic"
    assert triage["rule_hit"].endswith("+conservative")
    assert triage["rules_version"]
    assert chain.metadata["execution"]["initial_route"] == "agentic"


def test_slow_classifier_is_bounded_and_falls_back_deep(service, monkeypatch) -> None:
    import threading

    from agentic_graphrag.agent import pipeline_tiers

    release = threading.Event()
    monkeypatch.setattr(
        pipeline_tiers, "classify_with_llm", lambda *_a, **_k: release.wait(5) and None
    )
    tiers = get_config().query_tiers.model_copy(deep=True)
    tiers.routing.classifier_timeout_ms = 50
    budget = BudgetTracker()
    try:
        events = iter_query_progress(
            "Tell me something unusual about the supply market",
            _executor(service),
            ScriptedLLM(budget),
            options=_options(budget, tiers=tiers),
        )
        first = next(events)
    finally:
        release.set()
    assert first[0] == StreamEvent.TRIAGE
    assert first[1]["route"] == "agentic"


@pytest.mark.parametrize("question", ["hello", "你好", "what can you do"])
def test_chitchat_never_builds_retrieval_dependencies(service, monkeypatch, question) -> None:
    from agentic_graphrag.app import query_dependencies

    def explode(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("retrieval dependencies must not be built for chit-chat")

    monkeypatch.setattr(query_run, "build_query_deps", explode)
    monkeypatch.setattr(query_stream, "query_dependencies", explode)
    monkeypatch.setattr(query_dependencies, "build_executor_for_service", explode)
    result = service.run_query(QueryRequest(question=question), tenant_id="t", user_id="u")
    assert result.metadata["execution"]["engine"] == "direct"
    frames = list(
        service.stream_query_events(QueryRequest(question=question), tenant_id="t", user_id="u")
    )
    assert frames[0][0] == StreamEvent.THINKING
    assert frames[-1][0] == StreamEvent.ANSWER


def test_cache_hit_gets_fresh_identity_and_zero_cost() -> None:
    svc = QueryService.create_offline()
    try:
        req = QueryRequest(question=QUESTION)
        first = svc.run_query(req, tenant_id="default", user_id="u")
        second = svc.run_query(req, tenant_id="default", user_id="u")
        assert second.metadata["cache_hit"] is True
        assert second.query_id != first.query_id
        execution = second.metadata["execution"]
        assert execution["cached_query_id"] == first.query_id
        assert execution["cache"] == "hit"
        assert second.cost.llm_calls == 0 and second.cost.tokens == 0
        assert svc.audit_store.get_for_tenant(second.query_id, "default") is not None
        other_mode = svc.run_query(
            QueryRequest(question=QUESTION, mode="deep"), tenant_id="default", user_id="u"
        )
        assert not other_mode.metadata.get("cache_hit")
    finally:
        svc.close()
