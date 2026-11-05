"""Live retrieval uses the query's provider, deadline and usage ledger without generation."""

import time

import pytest

from agentic_graphrag.app import wiring
from agentic_graphrag.app.query_service import QueryService
from agentic_graphrag.app.retrieval_test import RetrievalTestRequest, run_retrieval_test
from agentic_graphrag.config import Settings
from agentic_graphrag.core.deadline import QueryDeadline
from agentic_graphrag.governance.budget import BudgetTracker, DeadlineExceeded
from agentic_graphrag.llm.provider import LLMProvider, MockLLMProvider


def test_retrieval_diagnostic_uses_live_embeddings_and_accounts_usage(monkeypatch):
    svc = QueryService.create_offline()
    svc.allow_llm = True
    svc.settings = Settings(LLM_API_KEY="fixture-only")
    budgets = []

    class EmbedOnly(MockLLMProvider):
        def embed(self, text):
            assert self.budget is not None
            self.budget.check()
            self.budget.record_embedding(7)
            return super().embed(text)

        def complete(self, *args, **kwargs):
            raise AssertionError("diagnostic must never generate")

    def provider(**kwargs):
        budgets.append(kwargs.get("budget"))
        return EmbedOnly(budget=kwargs.get("budget"))

    monkeypatch.setattr(wiring, "build_llm_provider", provider)
    try:
        payload = run_retrieval_test(
            svc, RetrievalTestRequest(question="Apex", channels=["vector"]), tenant_id="t"
        )
        assert budgets and budgets[0] is not None
        assert payload["usage"]["embed_calls"] == 1
        assert payload["usage"]["total_tokens"] == 7
        assert payload["usage"]["llm_calls"] == 0
    finally:
        svc.close()


def test_cancelled_embedding_starts_no_http_request(monkeypatch):
    import httpx

    budget = BudgetTracker(deadline=QueryDeadline(time.monotonic() - 2, 1))
    llm = LLMProvider("fixture-only", budget=budget)

    def forbidden(*args, **kwargs):
        raise AssertionError("HTTP request started after the query deadline")

    monkeypatch.setattr(httpx, "Client", forbidden)
    with pytest.raises(DeadlineExceeded):
        llm.embed("Apex")
