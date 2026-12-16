"""Provider admission uses bounds, while receipts retain actual or unknown spend."""

from datetime import date

import pytest

from agentic_graphrag.eval.public.accounting import ledger_from_calls, provider_money
from agentic_graphrag.eval.public.manifest_models import PricePoint
from agentic_graphrag.eval.public.request_quota import RequestQuota, attach_quota, request_bound
from agentic_graphrag.eval.public.spend_guard import AbortRun
from agentic_graphrag.governance.provider_usage import UsageCapture, capture_usage, provider_call

PRICE = PricePoint(
    model_id="m",
    prompt_per_million=1,
    completion_per_million=2,
    embedding_per_million=1,
    rerank_per_call=0.01,
    as_of=date(2026, 11, 4),
    source="fixture",
)
CHAT = {"model": "m", "messages": [{"role": "user", "content": "Hello"}], "max_tokens": 20}


def test_schema_and_tool_arguments_are_included_in_request_bound():
    prompt, output = request_bound(CHAT, "chat")
    enriched = {**CHAT, "response_format": {"schema": "x" * 1000}, "tools": [{"name": "test"}]}
    assert request_bound(enriched, "chat")[0] >= prompt + 1000
    assert output == 20
    assert request_bound({"input": ["知识", "abc"]}, "embedding") == (9, 0)
    assert request_bound({"texts": ["document"], "query": "q"}, "rerank") == (9, 0)


def test_concurrent_reservations_prevent_dispatch_beyond_token_ceiling():
    bound = sum(request_bound(CHAT, "chat"))
    quota = RequestQuota(bound)
    release = quota.admit("m", "chat", CHAT)
    with pytest.raises(AbortRun, match="token ceiling"):
        quota.admit("m", "chat", CHAT)
    release()
    quota.admit("m", "chat", CHAT)()
    assert quota.pending_tokens == 0


def test_actual_usage_settles_and_failed_call_stops_further_dispatch():
    quota = RequestQuota(1000)
    capture = UsageCapture()
    attach_quota(capture, quota)
    with capture_usage(capture):
        with provider_call("m", "chat", payload=CHAT) as call:
            call.complete({"usage": {"prompt_tokens": 3, "completion_tokens": 2}})
        assert quota.tokens == 5 and quota.pending_tokens == 0
        with pytest.raises(OSError):
            with provider_call("m", "chat", payload=CHAT):
                raise OSError("provider connection failed after dispatch")
        with pytest.raises(AbortRun, match="unknown"):
            with provider_call("m", "chat", payload=CHAT):
                pytest.fail("new provider request admitted after unknown usage")
    assert len(capture.charges) == 2 and quota.pending_tokens == 0


def test_money_admission_reserves_rerank_calls_and_unknown_billing_stays_null():
    quota = RequestQuota(1000, (PRICE,), lambda: {"tokens": 1000, "money": 0.01})
    release = quota.admit("m", "rerank", {"texts": ["doc"]})
    with pytest.raises(AbortRun, match="money ceiling"):
        quota.admit("m", "rerank", {"texts": ["doc"]})
    release()
    failed = ledger_from_calls([{"model_id": "m", "kind": "rerank"}])
    success = ledger_from_calls([{"model_id": "m", "kind": "rerank", "completed": True}])
    assert provider_money(failed, (PRICE,)) is None
    assert provider_money(success, (PRICE,)) == 0.01
    assert success.provider_tokens is None  # a per-call price cannot invent token usage
    with pytest.raises(AbortRun, match="money ceiling"):
        quota.admit("unpriced", "chat", CHAT)


def test_index_remaining_limits_are_refreshed_between_calls():
    limits = {"tokens": 1000, "money": 1.0}
    quota = RequestQuota(1000, (PRICE,), lambda: limits)
    quota.admit("m", "chat", CHAT)()
    limits["tokens"] = 1
    with pytest.raises(AbortRun, match="token ceiling"):
        quota.admit("m", "chat", CHAT)
