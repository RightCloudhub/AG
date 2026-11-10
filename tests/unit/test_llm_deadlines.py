"""Query deadlines bind pooled HTTP calls without losing completed usage."""

from __future__ import annotations

import json

import httpx
import pytest

from agentic_graphrag.governance.budget import BudgetTracker
from agentic_graphrag.governance.execution import ExecutionStopped, execution_scope
from agentic_graphrag.llm.circuit import ROUTE_STRONG
from agentic_graphrag.llm.http_transport import ProviderHttpPool
from agentic_graphrag.llm.provider import LLMProvider
from agentic_graphrag.llm.transport import post_json

_REAL_CLIENT = httpx.Client
_BASE_URL = "https://gateway.test/v1"


@pytest.fixture
def http_probe(monkeypatch):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"ok": True})

    def client(**kwargs):
        return _REAL_CLIENT(**kwargs, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(httpx, "Client", client)
    return requests


@pytest.mark.parametrize("pooled", [False, True])
def test_remaining_query_time_bounds_every_http_phase(monkeypatch, http_probe, pooled):
    monkeypatch.setattr("agentic_graphrag.governance.execution.time.monotonic", lambda: 100.0)
    pool = ProviderHttpPool() if pooled else None
    try:
        with execution_scope() as control:
            control.deadline = 100.75
            assert post_json(
                "/chat/completions",
                {},
                base_url=_BASE_URL,
                api_key="test",
                timeout_seconds=60,
                pool=pool,
            ) == {"ok": True}
        assert http_probe[0].extensions["timeout"] == {
            "connect": 0.75,
            "read": 0.75,
            "write": 0.75,
            "pool": 0.75,
        }
    finally:
        if pool:
            pool.close()


def test_pool_reuses_connections_when_remaining_time_changes(http_probe):
    pool = ProviderHttpPool()
    try:
        first = pool.client(_BASE_URL, 40)
        assert pool.client(_BASE_URL, 3) is first
        assert pool.client("https://other.test/v1", 3) is not first
    finally:
        pool.close()


@pytest.mark.parametrize("pooled", [False, True])
def test_unscoped_http_keeps_bounded_connect_write_and_pool_timeouts(http_probe, pooled):
    pool = ProviderHttpPool() if pooled else None
    try:
        post_json(
            "/chat/completions",
            {},
            base_url=_BASE_URL,
            api_key="test",
            timeout_seconds=60,
            pool=pool,
        )
        assert http_probe[0].extensions["timeout"] == {
            "connect": 3.0,
            "read": 60.0,
            "write": 30.0,
            "pool": 3.0,
        }
    finally:
        if pool:
            pool.close()


def test_expired_query_starts_no_http_request(monkeypatch, http_probe):
    monkeypatch.setattr("agentic_graphrag.governance.execution.time.monotonic", lambda: 100.0)
    with execution_scope() as control:
        control.deadline = 99.0
        with pytest.raises(ExecutionStopped, match="timed out"):
            post_json(
                "/chat/completions", {}, base_url=_BASE_URL, api_key="test", timeout_seconds=60
            )
    assert not http_probe


def test_deadline_read_timeout_bypasses_answer_fallback_and_retry(monkeypatch):
    now = [100.0]
    monkeypatch.setattr("agentic_graphrag.governance.execution.time.monotonic", lambda: now[0])

    def handler(request):
        now[0] = 101.0
        raise httpx.ReadTimeout("deadline", request=request)

    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kwargs: _REAL_CLIENT(**kwargs, transport=httpx.MockTransport(handler)),
    )
    budget = BudgetTracker()
    llm = LLMProvider(api_key="test", budget=budget, cache_dir=None)
    try:
        with execution_scope() as control:
            control.deadline = 101.0
            with pytest.raises(ExecutionStopped, match="timed out"):
                llm.complete([])
            assert control.cancelled.is_set()
        assert budget.llm_calls == 0
        assert llm.circuits.route(ROUTE_STRONG).allow()
    finally:
        llm.close()


@pytest.mark.parametrize("cached", [False, True])
def test_cancelled_query_cannot_consume_or_write_a_completion_cache(monkeypatch, tmp_path, cached):
    budget = BudgetTracker()
    llm = LLMProvider(api_key="test", budget=budget, cache_dir=tmp_path)
    calls = []

    def post(*args, **kwargs):
        calls.append(1)
        if not cached:
            control.cancelled.set()
        return {
            "choices": [{"message": {"content": "paid"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 17, "completion_tokens": 5},
        }

    monkeypatch.setattr(llm, "_post", post)
    if cached:
        llm.complete([])
        llm.budget = None
    with execution_scope() as control:
        if cached:
            control.cancelled.set()
        with pytest.raises(ExecutionStopped, match="cancelled"):
            llm.complete([])
    assert len(calls) == 1
    assert (budget.llm_calls, budget.total_tokens) == (1, 22)
    assert bool(list(tmp_path.glob("*.json"))) is cached
    llm.close()


def test_completed_embedding_usage_survives_cancellation(monkeypatch, tmp_path):
    budget = BudgetTracker()
    llm = LLMProvider(api_key="test", budget=budget, cache_dir=tmp_path)

    def post(*args, **kwargs):
        control.cancelled.set()
        return {"data": [{"embedding": [1.0]}], "usage": {"total_tokens": 7}}

    monkeypatch.setattr(llm, "_post", post)
    with execution_scope() as control, pytest.raises(ExecutionStopped, match="cancelled"):
        llm.embed("query")
    assert (budget.embed_calls, budget.total_tokens) == (1, 7)
    assert not list(tmp_path.glob("*.json"))
    llm.close()


def test_cancelled_query_does_not_read_cached_embedding(monkeypatch, tmp_path):
    llm = LLMProvider(api_key="test", cache_dir=tmp_path)
    monkeypatch.setattr(
        llm, "_post", lambda *a, **kw: {"data": [{"embedding": [1.0]}], "usage": {}}
    )
    assert llm.embed("query") == [1.0]
    with execution_scope() as control:
        control.cancelled.set()
        with pytest.raises(ExecutionStopped, match="cancelled"):
            llm.embed("query")
    assert llm.usage["cache_hits"] == 0
    assert all(json.loads(p.read_text()) for p in tmp_path.glob("*.json"))
    llm.close()


def test_nested_timeout_cannot_extend_the_existing_query_deadline(monkeypatch):
    now = [100.0]
    monkeypatch.setattr("agentic_graphrag.governance.execution.time.monotonic", lambda: now[0])
    with execution_scope() as control:
        control.start_timeout(5)
        assert control.deadline == 105.0
        now[0] = 101.0
        control.start_timeout(10)
        assert control.deadline == 105.0
        control.start_timeout(0)
        assert control.deadline == 105.0
