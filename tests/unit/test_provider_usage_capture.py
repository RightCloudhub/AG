"""Model-specific accounting keeps unknown spend and completion cache hits honest."""

from datetime import date

import httpx
import pytest

from agentic_graphrag.core.ports.llm import Message
from agentic_graphrag.eval.public.accounting import ledger_from_calls, provider_money
from agentic_graphrag.eval.public.manifest_models import PricePoint
from agentic_graphrag.governance.budget import BudgetTracker
from agentic_graphrag.governance.provider_usage import UsageCapture, capture_usage
from agentic_graphrag.llm.provider import LLMProvider


def test_cache_hit_does_not_rebill_usage_and_seed_is_forwarded(tmp_path, monkeypatch):
    payloads = []

    def post(_client, path, **kwargs):
        payloads.append(kwargs["json"])
        return httpx.Response(
            200,
            request=httpx.Request("POST", "http://fixture" + path),
            json={
                "choices": [{"message": {"content": "A"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        )

    monkeypatch.setattr(httpx.Client, "post", post)
    budget = BudgetTracker()
    llm = LLMProvider("fixture", cache_dir=tmp_path, budget=budget)
    with capture_usage(UsageCapture(seed=17)) as captured:
        for _ in range(2):
            assert llm.complete([Message(role="user", content="q")]) == "A"
    assert len(payloads) == 1 and payloads[0]["seed"] == 17
    assert budget.llm_calls == 1 and budget.total_tokens == 15
    assert ledger_from_calls(captured.snapshot()).provider_tokens == 15


def test_provider_failure_is_an_unknown_charge_with_a_durable_dispatch(tmp_path, monkeypatch):
    def fail(*args, **kwargs):
        raise httpx.ReadTimeout("fixture")

    monkeypatch.setattr(httpx.Client, "post", fail)
    capture = UsageCapture(path=tmp_path / "usage.jsonl")
    with capture_usage(capture), pytest.raises(httpx.ReadTimeout):
        LLMProvider("fixture").embed("q")
    ledger = ledger_from_calls(capture.snapshot())
    assert ledger.embed_calls == 1 and ledger.embed_tokens is None
    assert ledger.provider_tokens is None
    assert '"event": "dispatch"' in capture.path.read_text()


def test_prices_are_applied_to_each_model_and_kind():
    calls = [
        dict(model_id="reader", kind="chat", prompt_tokens=100, completion_tokens=10, tokens=110),
        dict(model_id="judge", kind="chat", prompt_tokens=20, completion_tokens=2, tokens=22),
        dict(model_id="embedding", kind="embedding", tokens=50),
    ]
    ledger = ledger_from_calls(calls)
    prices = [
        PricePoint(
            model_id=model,
            prompt_per_million=rate,
            completion_per_million=rate,
            embedding_per_million=rate,
            as_of=date(2026, 11, 4),
        )
        for model, rate in (("reader", 2), ("judge", 1), ("embedding", 0.1))
    ]
    assert ledger.provider_tokens == 182
    assert provider_money(ledger, prices) == pytest.approx(0.000247)
    assert provider_money(ledger, prices[:-1]) is None
