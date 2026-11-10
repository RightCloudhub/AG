"""Service-owned HTTP pools reuse connections while keeping query and auth state separate."""

from __future__ import annotations

from dataclasses import replace

import httpx
import pytest

from agentic_graphrag.app.query_dependencies import query_dependencies
from agentic_graphrag.app.query_service import QueryService
from agentic_graphrag.config import AppConfig, Settings
from agentic_graphrag.core.models import ModelRole
from agentic_graphrag.core.ports.llm import Message
from agentic_graphrag.governance.budget import BudgetTracker
from agentic_graphrag.llm.http_transport import ProviderHttpPool
from agentic_graphrag.llm.provider import LLMProvider
from agentic_graphrag.llm.role_provider import RoleLLMProvider

_REAL_CLIENT = httpx.Client


@pytest.fixture
def http_probe(monkeypatch):
    requests, clients = [], []

    def handler(request):
        requests.append(request)
        account = request.headers.get("authorization", "").removeprefix("Bearer ")
        return httpx.Response(
            200,
            headers={"Set-Cookie": f"account={account}; Path=/"},
            json={
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 2, "completion_tokens": 3},
            },
        )

    def client(**kwargs):
        result = _REAL_CLIENT(**kwargs, transport=httpx.MockTransport(handler))
        clients.append(result)
        return result

    monkeypatch.setattr(httpx, "Client", client)
    yield requests, clients
    for client in clients:
        client.close()


def test_query_client_close_keeps_shared_connection_and_separate_usage(http_probe):
    requests, clients = http_probe
    pool = ProviderHttpPool()
    first = LLMProvider(api_key="account-a", budget=BudgetTracker())
    second = LLMProvider(api_key="account-a", budget=BudgetTracker())
    try:
        first.use_http_pool(pool)
        second.use_http_pool(pool)
        assert first.complete([Message(role="user", content="first")]) == "ok"
        first.close()
        assert not clients[0].is_closed
        assert second.complete([Message(role="user", content="second")]) == "ok"
        assert len(clients) == 1 and len(requests) == 2
        assert first.usage["chat_calls"] == second.usage["chat_calls"] == 1
        assert first.budget is not second.budget
        assert first.budget.total_tokens == second.budget.total_tokens == 5
    finally:
        first.close()
        second.close()
        pool.close()
    assert clients[0].is_closed


def test_credentials_partition_connections_and_cookie_state(http_probe):
    requests, clients = http_probe
    pool = ProviderHttpPool()
    first = LLMProvider(api_key="account-a")
    second = LLMProvider(api_key="account-b")
    try:
        first.use_http_pool(pool)
        second.use_http_pool(pool)
        first.complete([])
        second.complete([])
        first.complete([])
        assert len(clients) == 2
        assert requests[0].headers["authorization"] == "Bearer account-a"
        assert requests[1].headers["authorization"] == "Bearer account-b"
        assert "cookie" not in requests[1].headers
        assert requests[2].headers["cookie"] == "account=account-a"
        assert "account-a" not in repr(list(pool._clients))
        assert "account-b" not in repr(list(pool._clients))
    finally:
        first.close()
        second.close()
        pool.close()


def test_legacy_standalone_provider_still_closes_its_own_connections(http_probe):
    _requests, clients = http_probe
    llm = LLMProvider(api_key="account-a")
    llm.complete([])
    llm.close()
    assert clients[0].is_closed


def test_role_clients_borrow_the_same_pool_and_do_not_own_its_lifetime(http_probe):
    _requests, clients = http_probe
    children = {role: LLMProvider(api_key="account-a") for role in ModelRole}
    llm = RoleLLMProvider(children, embedding_model="space")
    pool = ProviderHttpPool()
    try:
        llm.use_http_pool(pool)
        for child in children.values():
            child.complete([])
        assert len(clients) == 1
        llm.close()
        assert not clients[0].is_closed
    finally:
        llm.close()
        pool.close()


def test_scoped_services_share_pool_but_query_clients_keep_distinct_budgets(tmp_path):
    cfg = AppConfig()
    cfg.paths.processed_dir = str(tmp_path / "runtime")
    cfg.paths.cache_dir = str(tmp_path / "cache")
    service = QueryService.create_offline(
        cfg=cfg, settings=Settings(llm_api_key="account-a"), seed_triples=tmp_path / "empty"
    )
    service.allow_llm = True
    try:
        scoped = replace(service, parent=service)
        first_budget, second_budget = BudgetTracker(), BudgetTracker()
        _first_executor, first = query_dependencies(service, first_budget, tenant_id="alpha")
        _second_executor, second = query_dependencies(scoped, second_budget, tenant_id="beta")
        assert first.http_pool is second.http_pool is service.llm_http_pool
        assert first.budget is first_budget and second.budget is second_budget
        assert first is not second
    finally:
        service.close()
