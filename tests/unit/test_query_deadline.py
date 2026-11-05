"""One wall-clock deadline for JSON and SSE (plan L-05/L-06)."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Iterator
from contextvars import ContextVar
from typing import Any

import pytest

from agentic_graphrag.agent.guardrails import GuardrailConfig, Guardrails
from agentic_graphrag.api.sse_bridge import bridge_events
from agentic_graphrag.app import query_agent
from agentic_graphrag.app.contracts import QueryRequest
from agentic_graphrag.app.errors import ApiError
from agentic_graphrag.app.query_exec import start_execution
from agentic_graphrag.app.query_service import QueryService
from agentic_graphrag.app.query_settlement import BudgetSettlement
from agentic_graphrag.core.deadline import (
    CANCEL_DISCONNECT,
    CANCEL_TIMEOUT,
    QueryDeadline,
    effective_timeout_seconds,
)
from agentic_graphrag.core.enums import StreamEvent
from agentic_graphrag.core.reasoning import ReasoningChain
from agentic_graphrag.governance.budget import BudgetExceeded, BudgetTracker, DeadlineExceeded
from agentic_graphrag.governance.budget_policy import MultiLevelBudget

QUESTION = "Who is the CEO of Apex Holdings?"


@pytest.mark.parametrize(
    ("timeout_ms", "cap", "expected"),
    [(100, 45, 0.1), (600_000, 45, 45.0), (None, 45, 45.0), (2500, 0, 2.5), (None, 0, 0.0)],
)
def test_timeout_override_keeps_milliseconds_and_never_extends(timeout_ms, cap, expected) -> None:
    assert effective_timeout_seconds(timeout_ms, cap) == pytest.approx(expected)


def test_request_timeout_cannot_extend_configured_cap() -> None:
    svc = QueryService.create_offline()
    try:
        cap = svc.cfg.guardrails.query_timeout_seconds
        guard = GuardrailConfig.from_app_config(svc.cfg, query_timeout_seconds=600.0)
        assert guard.query_timeout_seconds == cap
        short = GuardrailConfig.from_app_config(svc.cfg, query_timeout_seconds=0.1)
        assert short.query_timeout_seconds == pytest.approx(0.1)
        execution = start_execution(
            svc, QueryRequest(question=QUESTION, timeout_ms=100), tenant_id="t", user_id="u"
        )
        assert execution.deadline.total_seconds == pytest.approx(0.1)
    finally:
        svc.close()


def test_finalization_reserve_never_consumes_a_subsecond_budget() -> None:
    deadline = QueryDeadline.start(0.2, finalize_reserve_seconds=1.5)
    work = deadline.work_remaining()
    assert work is not None and work > 0


def test_guardrails_stop_at_the_reserve_and_on_cancellation() -> None:
    deadline = QueryDeadline(time.monotonic() - 9.5, 10.0, finalize_reserve_seconds=1.0)
    guards = Guardrails(GuardrailConfig(max_hops=5).with_deadline(deadline))
    guards.on_hop_start()
    assert guards.state.tripped and "query_timeout" in guards.state.reason

    cancelled = QueryDeadline.start(10.0)
    cancelled.cancel(CANCEL_DISCONNECT)
    guards = Guardrails(GuardrailConfig(max_hops=5).with_deadline(cancelled))
    guards.on_hop_start()
    assert guards.state.tripped and CANCEL_DISCONNECT in guards.state.reason


def test_budget_refuses_new_calls_but_records_late_usage() -> None:
    deadline = QueryDeadline.start(10.0)
    budget = BudgetTracker(deadline=deadline)
    deadline.cancel(CANCEL_TIMEOUT)
    with pytest.raises(DeadlineExceeded) as raised:
        budget.check()
    assert isinstance(raised.value, BudgetExceeded)
    budget.record_call(7, 3)
    assert (budget.llm_calls, budget.total_tokens) == (1, 10)


def _service_with_budget() -> QueryService:
    svc = QueryService.create_offline()
    svc.multi_budget = MultiLevelBudget()
    svc.enable_cache = False
    return svc


def test_settlement_is_exactly_once() -> None:
    svc = _service_with_budget()
    try:
        settlement = BudgetSettlement(svc, "t", "u")
        settlement.reserve()
        budget = BudgetTracker()
        budget.record_call(100, 20)
        assert settlement.settle(budget) is True
        assert settlement.settle(budget) is False
        usage = svc.multi_budget.snapshot(tenant_id="t")["tenants"]["t"]
        assert usage["llm_calls"] == 1
        assert usage["tokens"] == 120
    finally:
        svc.close()


def test_failed_run_without_calls_is_free() -> None:
    svc = _service_with_budget()
    try:
        settlement = BudgetSettlement(svc, "t", "u")
        settlement.reserve()
        assert settlement.settle(BudgetTracker())
        usage = svc.multi_budget.snapshot(tenant_id="t")["tenants"]["t"]
        assert usage["llm_calls"] == 0
        assert usage["cost_units"] == 0
    finally:
        svc.close()


def test_json_timeout_cancels_and_attributes_late_usage(monkeypatch) -> None:
    svc = _service_with_budget()
    release = threading.Event()
    stopped: list[bool] = []
    captured: dict[str, Any] = {}

    def slow_run(question: str, _executor: Any, _llm: Any, *, options: Any) -> ReasoningChain:
        captured["deadline"] = options.deadline
        release.wait(5)
        stopped.append(options.deadline.cancelled)
        options.budget.record_call(40, 2)
        return ReasoningChain(question=question)

    monkeypatch.setattr(query_agent, "agent_run_query", slow_run)
    try:
        with pytest.raises(ApiError) as raised:
            svc.run_query(
                QueryRequest(question="Find the supply market", timeout_ms=100),
                tenant_id="t",
                user_id="u",
            )
        assert raised.value.status_code == 504
        assert "0.1s" in raised.value.message
        assert captured["deadline"].cancelled
        release.set()
        for _ in range(200):
            if svc.multi_budget.snapshot(tenant_id="t")["tenants"]["t"]["tokens"]:
                break
            time.sleep(0.01)
        usage = svc.multi_budget.snapshot(tenant_id="t")["tenants"]["t"]
        assert stopped == [True]
        assert (usage["llm_calls"], usage["tokens"]) == (1, 42)
    finally:
        release.set()
        svc.close()


def _collect(events: Iterator[Any], deadline: QueryDeadline) -> list[Any]:
    async def run() -> list[Any]:
        return [frame async for frame in bridge_events(events, deadline)]

    return asyncio.run(run())


def test_bridge_keeps_the_event_loop_free_during_a_blocking_step() -> None:
    release = threading.Event()

    def blocking() -> Iterator[tuple[str, dict[str, Any]]]:
        yield "thinking", {}
        release.wait(5)
        yield "answer", {}

    async def run() -> tuple[list[str], int]:
        ticks = 0

        async def heartbeat() -> None:
            nonlocal ticks
            while not release.is_set():
                ticks += 1
                await asyncio.sleep(0.005)

        beat = asyncio.create_task(heartbeat())
        asyncio.get_running_loop().call_later(0.1, release.set)
        frames = [name async for name, _ in bridge_events(blocking(), QueryDeadline.start(5))]
        await beat
        return frames, ticks

    frames, ticks = asyncio.run(run())
    assert frames == ["thinking", "answer"]
    assert ticks >= 5


def test_bridge_timeout_emits_an_error_and_closes_after_the_step() -> None:
    release = threading.Event()
    closed = threading.Event()

    def stuck() -> Iterator[tuple[str, dict[str, Any]]]:
        try:
            yield "thinking", {}
            release.wait(5)
            yield "never", {}
        finally:
            closed.set()

    deadline = QueryDeadline.start(0.05)
    frames = _collect(stuck(), deadline)
    assert [name for name, _ in frames] == ["thinking", StreamEvent.ERROR]
    assert frames[-1][1]["reason"] == CANCEL_TIMEOUT
    assert deadline.cancel_token.reason == CANCEL_TIMEOUT
    assert not closed.is_set()
    release.set()
    assert closed.wait(2)


def test_bridge_disconnect_cancels_the_query_and_closes_the_iterator() -> None:
    closed = threading.Event()

    def endless() -> Iterator[tuple[str, dict[str, Any]]]:
        try:
            while True:
                yield "thinking", {}
        finally:
            closed.set()

    deadline = QueryDeadline.start(5)

    async def run() -> None:
        stream = bridge_events(endless(), deadline)
        await anext(stream)
        await stream.aclose()

    asyncio.run(run())
    assert deadline.cancel_token.reason == CANCEL_DISCONNECT
    assert closed.wait(2)


def test_bridge_keeps_context_across_worker_steps() -> None:
    marker: ContextVar[str] = ContextVar("marker", default="unset")

    def stream() -> Iterator[tuple[str, dict[str, Any]]]:
        yield "first", {"value": marker.get()}
        marker.set("inner")
        yield "second", {"value": marker.get()}
        yield "third", {"value": marker.get()}

    async def run() -> list[str]:
        marker.set("request")
        return [p["value"] async for _, p in bridge_events(stream(), QueryDeadline.start(5))]

    assert asyncio.run(run()) == ["request", "inner", "inner"]
