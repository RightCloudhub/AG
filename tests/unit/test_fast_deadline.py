"""Fast/classifier phase limits preserve the original query budget on escalation."""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass

import httpx
import pytest

from agentic_graphrag.agent import fast_policy, pipeline_tiers
from agentic_graphrag.agent.fast_policy import FastRequest, run_fast_attempt
from agentic_graphrag.agent.options import QueryOptions
from agentic_graphrag.agent.pipeline import _StreamCtx
from agentic_graphrag.agent.triage import Route
from agentic_graphrag.app.query_service import QueryService
from agentic_graphrag.app.wiring import build_executor_for_service
from agentic_graphrag.config import get_config
from agentic_graphrag.config_query import FastTierConfig
from agentic_graphrag.config_rerank import RerankConfig
from agentic_graphrag.core.deadline import (
    CANCEL_DISCONNECT,
    QueryDeadline,
    phase_deadline,
    phase_remaining,
)
from agentic_graphrag.core.ports.stores import ChunkRecord
from agentic_graphrag.governance.budget import (
    BudgetTracker,
    DeadlineExceeded,
    PhaseDeadlineExceeded,
)
from agentic_graphrag.llm.http_timeout import provider_timeout
from agentic_graphrag.retrieval.rerank_http import HttpCrossEncoderReranker

QUESTION = "Who is the CEO of Apex Holdings?"
CHUNK_TEXT = "The CEO of Apex Holdings is Elena Varga."
EVIDENCE_ID = re.compile(r"^\[([^\]]+)\]", re.MULTILINE)


@dataclass
class Clock:
    now: float = 100.0

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(time, "monotonic", lambda: clock.now)
    return clock


@pytest.fixture
def executor():
    service = QueryService.create_offline()
    service.bundle.fulltext.clear()
    service.bundle.fulltext.index(
        [ChunkRecord(chunk_id=f"c{i}", doc_id="d1", text=CHUNK_TEXT, index=i) for i in range(2)]
    )
    try:
        yield build_executor_for_service(
            bundle=service.bundle,
            cfg=service.cfg,
            settings=service.settings,
            allow_llm=False,
            known_entities=service.known_entities,
            retrieval_cache=None,
            enable_cache=False,
            tenant_id="default",
        )
    finally:
        service.close()


class ScriptedLLM:
    supports_entailment = False

    def __init__(self, budget, *, clock=None, slow_call=0):
        self.budget = budget
        self.clock = clock
        self.slow_call = slow_call
        self.calls = 0
        self.timeouts = []

    def complete(self, messages, **_kwargs):
        self.budget.check()
        self.timeouts.append(provider_timeout(30, self.budget).as_dict())
        self.calls += 1
        if self.clock is not None and self.calls == self.slow_call:
            self.clock.advance(2)
        self.budget.record_call(10, 5, inflight=True)
        text = "\n".join(message.content for message in messages)
        if "Claim 0:" in text:
            return json.dumps({"verdicts": [{"index": 0, "label": "entailed"}]})
        found = EVIDENCE_ID.search(text)
        assert found is not None
        return json.dumps(
            {
                "answer": "Elena Varga",
                "status": "answered",
                "claims": [{"text": CHUNK_TEXT, "evidence_ids": [found.group(1)]}],
            }
        )


def request(executor, budget, llm):
    return FastRequest(
        question=QUESTION,
        executor=executor,
        llm=llm,
        config=FastTierConfig(soft_deadline_ms=1000),
        budget=budget,
        deadline=budget.deadline,
        tenant_id="default",
        query_id="original-query",
    )


@pytest.mark.parametrize(
    ("entailment", "slow_call", "expected_calls"),
    [(False, 1, 1), (True, 2, 2), (True, 1, 1)],
)
def test_slow_synthesis_or_validation_escalates_with_evidence_and_spend(
    executor, clock, monkeypatch, entailment, slow_call, expected_calls
):
    deadline = QueryDeadline.start(60)
    budget = BudgetTracker(deadline=deadline)
    llm = ScriptedLLM(budget, clock=clock, slow_call=slow_call)
    llm.supports_entailment = entailment
    monkeypatch.setattr(get_config().llm, "entailment_check", True)

    attempt = run_fast_attempt(request(executor, budget, llm))

    assert attempt.escalation_reason == "fast_budget_exhausted"
    assert len(attempt.candidates) == 2
    assert attempt.chain.query_id == "original-query"
    assert attempt.chain.cost.llm_calls == llm.calls == expected_calls
    assert attempt.chain.cost.tokens == budget.total_tokens == 15 * expected_calls
    assert budget.deadline is deadline and not deadline.cancelled
    assert deadline.started_at == 100 and deadline.total_seconds == 60
    assert deadline.remaining() == 58
    assert phase_remaining() is None
    # Deep can use the same tracker after the fast scope exits.
    budget.check()
    assert provider_timeout(30, budget).read == 30


@pytest.mark.parametrize("setup_seconds", [0, 0.75])
def test_provider_and_rerank_timeouts_include_setup_time(
    executor, clock, monkeypatch, setup_seconds
):
    budget = BudgetTracker(deadline=QueryDeadline.start(60))
    llm = ScriptedLLM(budget)
    timeouts = []

    def post(_url, *, json, timeout):
        timeouts.append(timeout)
        return httpx.Response(
            200,
            json=[{"index": i, "score": 1.0} for i in range(len(json["texts"]))],
            request=httpx.Request("POST", _url),
        )

    monkeypatch.setattr(httpx, "post", post)
    executor.reranker = HttpCrossEncoderReranker("http://fixture.invalid", budget=budget)
    clock.advance(setup_seconds)

    attempt = run_fast_attempt(request(executor, budget, llm))

    assert not attempt.escalation_reason
    assert timeouts == [pytest.approx(1 - setup_seconds)]
    assert llm.calls == 1
    assert set(llm.timeouts[0].values()) == {1 - setup_seconds}


def test_exhausted_fast_budget_skips_retrieval_and_synthesis(executor, clock, monkeypatch):
    budget = BudgetTracker(deadline=QueryDeadline.start(60))
    llm = ScriptedLLM(budget)
    clock.advance(1.1)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("expired fast attempt must not dispatch retrieval")

    monkeypatch.setattr(fast_policy, "run_retrieval", forbidden)
    attempt = run_fast_attempt(request(executor, budget, llm))

    assert attempt.escalation_reason == "fast_budget_exhausted"
    assert attempt.candidates == [] and llm.calls == 0
    budget.check()


def test_expired_rerank_keeps_fused_evidence_and_stops_new_batches(executor, clock, monkeypatch):
    budget = BudgetTracker(deadline=QueryDeadline.start(60))
    llm = ScriptedLLM(budget)
    requests = []

    def post(url, *, json, timeout):
        requests.append(json)
        clock.advance(2)
        return httpx.Response(
            200, json=[{"index": 0, "score": 1.0}], request=httpx.Request("POST", url)
        )

    monkeypatch.setattr(httpx, "post", post)
    executor.reranker = HttpCrossEncoderReranker(
        "http://fixture.invalid", budget=budget, cfg=RerankConfig(batch_size=1)
    )
    attempt = run_fast_attempt(request(executor, budget, llm))

    assert attempt.escalation_reason == "fast_budget_exhausted"
    assert len(attempt.candidates) == 2
    assert attempt.candidates == attempt.snapshot.fused
    assert attempt.snapshot.rerank.fallback == "PhaseDeadlineExceeded"
    assert not attempt.snapshot.rerank.applied
    assert len(requests) == 1 and llm.calls == 0
    budget.check()


def test_classifier_retry_stays_expired_after_caller_continues(executor, monkeypatch):
    deadline = QueryDeadline.start(10)
    budget = BudgetTracker(deadline=deadline)
    entered, release, blocked, finished = (threading.Event() for _ in range(4))

    class DelayedLLM:
        def complete(self, *_args, **_kwargs):
            try:
                budget.check()
            except PhaseDeadlineExceeded:
                blocked.set()
                raise
            entered.set()
            assert release.wait(5)
            budget.record_call(8, 2, inflight=True)
            return "invalid JSON that would otherwise cause a classifier retry"

    original = pipeline_tiers.classify_with_llm

    def classify(*args, **kwargs):
        try:
            return original(*args, **kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(pipeline_tiers, "classify_with_llm", classify)
    tiers = get_config().query_tiers.model_copy(deep=True)
    tiers.routing.classifier_timeout_ms = 50
    opts = QueryOptions(budget=budget, deadline=deadline, tiers=tiers)
    ctx = _StreamCtx(
        "Tell me something unusual about the supply market", executor, DelayedLLM(), opts, opts
    )
    started = time.monotonic()
    try:
        decision = pipeline_tiers.decide_tier(ctx)
        assert decision.route == Route.AGENTIC and entered.is_set()
        assert time.monotonic() - started < 0.7
        assert budget.deadline is deadline and not deadline.cancelled
        # The caller's scope is restored even while the classifier is still in flight.
        budget.check()
        budget.record_call(3, 2)
        release.set()
        assert finished.wait(2) and blocked.is_set()
        assert budget.llm_calls == 2 and budget.total_tokens == 15
    finally:
        release.set()
        assert finished.wait(2)


@pytest.mark.parametrize("cancelled", [False, True])
def test_parent_expiry_or_cancellation_takes_priority_over_phase(clock, cancelled):
    deadline = QueryDeadline.start(1)
    budget = BudgetTracker(deadline=deadline)
    with phase_deadline(0.1, parent=deadline):
        clock.advance(2)
        if cancelled:
            deadline.cancel(CANCEL_DISCONNECT)
        with pytest.raises(DeadlineExceeded) as error:
            provider_timeout(30, budget)
        assert (CANCEL_DISCONNECT if cancelled else "query_timeout") in str(error.value)


def test_nested_phase_cannot_extend_outer_or_parent_work_budget(clock):
    deadline = QueryDeadline.start(10, finalize_reserve_seconds=2)
    budget = BudgetTracker(deadline=deadline)
    with phase_deadline(20, parent=deadline):
        assert phase_remaining() == 8
        with phase_deadline(1):
            with phase_deadline(20):
                assert budget.request_timeout(30) == 1
                clock.advance(2)
                with pytest.raises(PhaseDeadlineExceeded):
                    budget.check()
            with pytest.raises(PhaseDeadlineExceeded):
                budget.check()
        assert budget.request_timeout(30) == 6
    assert budget.request_timeout(30) == 8
