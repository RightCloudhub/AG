"""Completed HTTP replies keep their cost even when JSON decoding fails."""

import asyncio
import json

import httpx
import pytest
from pydantic import BaseModel

from agentic_graphrag.core.enums import LLMRole
from agentic_graphrag.core.reasoning import ReasoningChain, validate_reasoning_chain
from agentic_graphrag.governance.budget import (
    BudgetExceeded,
    BudgetTracker,
    apply_budget,
    role_scope,
)
from agentic_graphrag.knowledge.embedding_batch import retryable
from agentic_graphrag.llm.circuit import ROUTE_LIGHT, ROUTE_STRONG
from agentic_graphrag.llm.provider import LLMProvider
from agentic_graphrag.llm.structured import complete_structured
from agentic_graphrag.llm.transport import post_json

_REAL_CLIENT = httpx.Client
_BAD_BODIES = ["not json", "[]", "null"]
_CHAT = {"choices": [{"message": {"content": "ok"}}]}
_EMBED = {"data": [{"embedding": [1.0], "index": 0}]}
_USAGE = {"prompt_tokens": 2, "completion_tokens": 3}


class _Reply(BaseModel):
    ok: bool


@pytest.fixture(params=[False, True], ids=["unpooled", "pooled"])
def gateway(monkeypatch, request):
    replies, requests = [], []

    def handler(req):
        requests.append(req)
        reply = replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kwargs: _REAL_CLIENT(**kwargs, transport=httpx.MockTransport(handler)),
    )
    if not request.param:
        monkeypatch.setattr(
            "agentic_graphrag.llm.provider.post_json",
            lambda *args, **kwargs: post_json(*args, **{**kwargs, "pool": None}),
        )
    parent = BudgetTracker(max_llm_calls=1)
    llm = LLMProvider(api_key="stub", budget=BudgetTracker(max_llm_calls=1, parent=parent))
    try:
        yield llm, replies, requests
    finally:
        llm.close()


def _assert_usage(llm, *, embedding=False, unknown=1, parse_failures=0, tokens=0):
    role = "embedding" if embedding else "planner"
    for budget in (llm.budget, llm.budget.parent):
        assert (budget.llm_calls, budget.embed_calls) == ((0, 1) if embedding else (1, 0))
        assert budget.total_tokens == tokens
        usage = budget.role_usage()[role]
        assert usage["calls"] == 1
        assert usage["parse_failures"] == parse_failures
        assert usage["unknown_usage_calls"] == unknown
        chain = ReasoningChain(question="q")
        apply_budget(chain, budget)
        validated = validate_reasoning_chain(chain.to_contract_dict())
        assert validated.metadata["llm_by_role"][role]["unknown_usage_calls"] == unknown
    assert llm.usage["embedding_calls" if embedding else "chat_calls"] == 1


@pytest.mark.parametrize("body", _BAD_BODIES)
def test_undecodable_chat_is_paid_and_blocks_second_request(gateway, body):
    llm, replies, requests = gateway
    replies.append(httpx.Response(200, text=body))
    with role_scope(LLMRole.PLANNER), pytest.raises(ValueError) as error:
        llm.complete([])
    _assert_usage(llm, parse_failures=1)
    assert type(error.value).__name__ == "ResponseDecodeError"
    assert not retryable(error.value)
    with pytest.raises(BudgetExceeded, match="max_llm_calls"):
        llm.complete([])
    assert len(requests) == 1


@pytest.mark.parametrize("body", _BAD_BODIES)
@pytest.mark.parametrize("method", ["embed", "embed_for_model", "embed_many"])
def test_undecodable_embedding_is_paid(gateway, body, method):
    llm, replies, requests = gateway
    replies.append(httpx.Response(200, text=body))
    args = {"embed": ("q",), "embed_for_model": ("q", "model"), "embed_many": (["q"],)}
    with role_scope(LLMRole.PLANNER), pytest.raises(ValueError) as error:
        getattr(llm, method)(*args[method])
    _assert_usage(llm, embedding=True, parse_failures=1)
    assert type(error.value).__name__ == "ResponseDecodeError"
    assert not retryable(error.value)
    replies.append(httpx.Response(200, json={**_EMBED, "usage": {"total_tokens": 2}}))
    assert llm.embed("q") == [1.0]
    assert len(requests) == 2 and llm.budget.embed_calls == 2
    assert llm.budget.llm_calls == 0


@pytest.mark.parametrize("embedding", [False, True])
@pytest.mark.parametrize("failure", ["network", "timeout", "status", "cancel"])
def test_uncompleted_request_releases_budget(gateway, embedding, failure):
    llm, replies, requests = gateway
    replies.append(
        {
            "network": httpx.ConnectError("offline"),
            "timeout": httpx.ReadTimeout("offline"),
            "status": httpx.Response(503, text="not json"),
            "cancel": asyncio.CancelledError(),
        }[failure]
    )
    call = (lambda: llm.embed("q")) if embedding else (lambda: llm.complete([]))
    with role_scope(LLMRole.PLANNER), pytest.raises((httpx.HTTPError, asyncio.CancelledError)):
        call()
    for budget in (llm.budget, llm.budget.parent):
        assert budget.llm_calls == budget.embed_calls == 0
        assert all(
            row["calls"] == row["parse_failures"] == 0 for row in budget.role_usage().values()
        )
    replies.append(httpx.Response(200, json={**(_EMBED if embedding else _CHAT), "usage": _USAGE}))
    with role_scope(LLMRole.PLANNER):
        call()
    _assert_usage(llm, embedding=embedding, unknown=0, tokens=2 if embedding else 5)
    assert len(requests) == 2


@pytest.mark.parametrize(
    "payload,unknown,parse_failures,tokens",
    [
        ({"choices": []}, 1, 1, 0),
        ({"choices": [], "usage": _USAGE}, 0, 1, 5),
        ({**_CHAT, "usage": {"prompt_tokens": "invalid"}}, 1, 1, 0),
        (_CHAT, 1, 0, 0),
        ({**_CHAT, "usage": None}, 1, 0, 0),
        ({**_CHAT, "usage": {}}, 1, 0, 0),
        ({**_CHAT, "usage": {"prompt_tokens": 0, "completion_tokens": 0}}, 0, 0, 0),
    ],
)
def test_decoded_chat_usage(gateway, payload, unknown, parse_failures, tokens):
    llm, replies, requests = gateway
    replies.append(httpx.Response(200, json=payload))
    with role_scope(LLMRole.PLANNER):
        if parse_failures:
            with pytest.raises(ValueError):
                llm.complete([])
        else:
            assert llm.complete([]) == "ok"
    _assert_usage(llm, unknown=unknown, parse_failures=parse_failures, tokens=tokens)
    with pytest.raises(BudgetExceeded):
        llm.complete([])
    assert len(requests) == 1


@pytest.mark.parametrize(
    "payload,unknown,fails,tokens",
    [
        ({"data": [], "usage": {"total_tokens": 3}}, 0, True, 3),
        ({**_EMBED, "usage": {"prompt_tokens": "invalid"}}, 1, True, 0),
        (_EMBED, 1, False, 0),
        ({**_EMBED, "usage": None}, 1, False, 0),
        ({**_EMBED, "usage": {}}, 1, False, 0),
        ({**_EMBED, "usage": {"total_tokens": 0}}, 0, False, 0),
        ({**_EMBED, "usage": {"prompt_tokens": 0}}, 0, False, 0),
    ],
)
def test_decoded_embedding_usage(gateway, payload, unknown, fails, tokens):
    llm, replies, _requests = gateway
    replies.append(httpx.Response(200, json=payload))
    with role_scope(LLMRole.PLANNER):
        if fails:
            with pytest.raises(ValueError):
                llm.embed("q")
        else:
            assert llm.embed("q") == [1.0]
    _assert_usage(llm, embedding=True, unknown=unknown, tokens=tokens)


@pytest.mark.parametrize("body", _BAD_BODIES)
def test_decode_failure_preserves_circuit_fallback_and_retry_classification(gateway, body):
    llm, replies, requests = gateway
    llm.budget.max_llm_calls = llm.budget.parent.max_llm_calls = 2
    llm.circuits.route(ROUTE_STRONG).failure_threshold = 1
    llm.fallback_to_light = True
    replies.extend(
        [httpx.Response(200, text=body), httpx.Response(200, json={**_CHAT, "usage": _USAGE})]
    )
    with role_scope(LLMRole.PLANNER), pytest.raises(ValueError):
        complete_structured(llm, [], _Reply, role=LLMRole.PLANNER)
    assert len(requests) == 1
    assert not llm.circuits.route(ROUTE_STRONG).allow()
    assert llm.circuits.route(ROUTE_LIGHT).allow()
    with role_scope(LLMRole.PLANNER):
        assert llm.complete([]) == "ok"
    assert json.loads(requests[1].content)["model"] == llm.light_model
    assert llm.budget.llm_calls == 2
    assert llm.budget.role_usage()["planner"]["parse_failures"] == 1


def test_unused_budget_adds_no_role_metadata():
    chain = ReasoningChain(question="q")
    apply_budget(chain, BudgetTracker())
    assert "llm_by_role" not in (chain.metadata or {})


@pytest.mark.parametrize("gateway", [True], indirect=True, ids=["pooled"])
def test_rerank_list_body_is_still_accepted(gateway):
    llm, replies, _requests = gateway
    rows = [{"index": 0, "score": 0.9}]
    replies.append(httpx.Response(200, json=rows))
    assert llm.http_pool.post(
        "/rerank", {}, base_url=llm.base_url, api_key=llm.api_key, timeout=1
    ) == {"results": rows}


@pytest.mark.parametrize("embedding", [False, True])
def test_decode_failure_records_provider_usage_without_budget(gateway, embedding):
    llm, replies, requests = gateway
    llm.budget = None
    replies.append(httpx.Response(200, text="null"))
    with pytest.raises(ValueError):
        if embedding:
            llm.embed("q")
        else:
            llm.complete([])
    assert llm.usage["embedding_calls" if embedding else "chat_calls"] == 1
    assert len(requests) == 1
