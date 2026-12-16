"""Unified deadline, phase limit, and provider usage capture regressions."""

from __future__ import annotations

import time
from dataclasses import dataclass

import httpx
import pytest

from agentic_graphrag.agent.guardrails import GuardrailConfig, Guardrails
from agentic_graphrag.config_rerank import RerankConfig
from agentic_graphrag.core.deadline import (
    CANCEL_DISCONNECT,
    QueryDeadline,
    effective_timeout_seconds,
    phase_deadline,
)
from agentic_graphrag.core.ports.llm import Message
from agentic_graphrag.governance.budget import (
    BudgetTracker,
    DeadlineExceeded,
    PhaseDeadlineExceeded,
)
from agentic_graphrag.governance.execution import ExecutionStopped, execution_scope
from agentic_graphrag.governance.provider_usage import UsageCapture, capture_usage
from agentic_graphrag.llm.http_timeout import provider_timeout
from agentic_graphrag.llm.http_transport import ResponseDecodeError
from agentic_graphrag.llm.provider import LLMProvider
from agentic_graphrag.retrieval.rerank_http import HttpCrossEncoderReranker

_REAL_CLIENT = httpx.Client


@dataclass
class _Clock:
    now: float = 100.0

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    clk = _Clock()
    monkeypatch.setattr(time, "monotonic", lambda: clk.now)
    return clk


@pytest.mark.parametrize(
    ("timeout_ms", "cap", "expected"),
    [(100, 45, 0.1), (600_000, 45, 45.0), (None, 45, 45.0), (2500, 0, 2.5), (None, 0, 0.0)],
)
def test_timeout_override_keeps_milliseconds_and_never_extends(timeout_ms, cap, expected) -> None:
    assert effective_timeout_seconds(timeout_ms, cap) == pytest.approx(expected)


def test_guardrails_trip_on_shared_deadline_and_finalize_reserve(clock: _Clock) -> None:
    deadline = QueryDeadline.start(10.0, finalize_reserve_seconds=2.0)
    guard_cfg = GuardrailConfig(max_hops=5, query_timeout_seconds=10.0).with_deadline(deadline)
    guards = Guardrails(guard_cfg)

    guards.on_hop_start()
    assert not guards.state.tripped

    clock.advance(8.5)
    guards.on_hop_start()
    assert guards.state.tripped
    assert "finalization reserve" in guards.state.reason

    deadline.cancel(CANCEL_DISCONNECT)
    with pytest.raises(DeadlineExceeded, match="cancelled"):
        guards.budget.check_deadline()


def test_provider_timeout_clamps_against_query_phase_and_execution(clock: _Clock) -> None:
    deadline = QueryDeadline.start(20.0)
    budget = BudgetTracker(deadline=deadline)
    with execution_scope() as control:
        control.deadline = clock.now + 5.0
        with phase_deadline(2.0, parent=deadline):
            timeout = provider_timeout(30.0, budget)
            assert timeout.read == pytest.approx(2.0)
            assert timeout.connect == pytest.approx(2.0)
            clock.advance(2.5)
            with pytest.raises(PhaseDeadlineExceeded):
                budget.check_deadline()
        # Caller outside phase still has the remaining execution / query time.
        timeout_after = provider_timeout(30.0, budget)
        assert timeout_after.read == pytest.approx(2.5)
        clock.advance(3.0)
        with pytest.raises(ExecutionStopped):
            budget.check_deadline()


def test_provider_usage_capture_preserves_decode_accounting_and_seed(tmp_path, monkeypatch) -> None:
    payloads: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        payloads.append(json.loads(request.content.decode("utf-8")))
        if len(payloads) == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "ok"}}],
                    "usage": {"prompt_tokens": 11, "completion_tokens": 4},
                },
            )
        return httpx.Response(200, content=b"not-json")

    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kwargs: _REAL_CLIENT(**kwargs, transport=httpx.MockTransport(handler)),
    )
    budget = BudgetTracker(max_llm_calls=5)
    llm = LLMProvider("key", budget=budget, cache_dir=tmp_path)
    capture = UsageCapture(seed=42, path=tmp_path / "usage.jsonl")
    try:
        with capture_usage(capture):
            assert llm.complete([Message(role="user", content="first")]) == "ok"
            with pytest.raises(ResponseDecodeError):
                llm.complete([Message(role="user", content="second")])
    finally:
        llm.close()

    assert payloads[0]["seed"] == 42
    charges = capture.snapshot()
    assert len(charges) == 2
    assert charges[0]["completed"] is True and charges[0]["tokens"] == 15
    assert charges[1]["completed"] is False and charges[1]["tokens"] is None
    assert budget.llm_calls == 2
    assert budget.total_tokens == 15
    assert '"event": "dispatch"' in (tmp_path / "usage.jsonl").read_text(encoding="utf-8")


def test_http_reranker_respects_budget_deadline_and_captures_usage(
    clock: _Clock, monkeypatch
) -> None:
    deadline = QueryDeadline.start(4.0)
    budget = BudgetTracker(deadline=deadline)
    seen_timeouts: list[float] = []

    def fake_post(url: str, *, json: dict[str, object], timeout: float) -> httpx.Response:
        seen_timeouts.append(timeout)
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"results": [{"index": 0, "score": 0.9}]},
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    reranker = HttpCrossEncoderReranker(
        "http://rerank.test/rerank",
        cfg=RerankConfig(kind="http", endpoint="http://rerank.test/rerank", timeout_seconds=10.0),
        budget=budget,
    )
    capture = UsageCapture()
    with capture_usage(capture):
        scores = reranker._score("q", ["doc"])
    assert scores == [0.9]
    assert seen_timeouts == [pytest.approx(4.0)]
    assert capture.snapshot()[0]["kind"] == "rerank"
    assert capture.snapshot()[0]["completed"] is True

    clock.advance(5.0)
    with pytest.raises(DeadlineExceeded):
        reranker._score("q", ["doc"])
