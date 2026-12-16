"""Settle completed remote calls even when their response payload is unusable."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from agentic_graphrag.core.enums import LLMRole
from agentic_graphrag.governance.budget import BudgetTracker
from agentic_graphrag.llm.http_transport import ResponseDecodeError
from agentic_graphrag.llm.responses import CompletionResponse, CompletionUsage, completion_text

if TYPE_CHECKING:
    from agentic_graphrag.llm.provider import LLMProvider


@contextmanager
def account_response(provider: LLMProvider, *, embedding: bool = False) -> Iterator[None]:
    budget = provider.budget
    if budget and not embedding:
        budget.reserve_call()
    try:
        yield
    except ResponseDecodeError:
        provider.usage["embedding_calls" if embedding else "chat_calls"] += 1
        if budget:
            budget.note_parse_failure(role=LLMRole.EMBEDDING if embedding else None)
            if embedding:
                budget.record_embedding(usage_known=False)
            else:
                budget.settle_call(usage_known=False)
        raise
    except BaseException:
        if budget and not embedding:
            budget.release_call()
        raise


def settle_completion(
    data: dict[str, Any], budget: BudgetTracker | None
) -> tuple[str, dict[str, Any]]:
    usage = CompletionUsage()
    usage_known = False
    try:
        usage = CompletionUsage.model_validate(data.get("usage") or {})
        usage_known = {"prompt_tokens", "completion_tokens"} <= usage.model_fields_set
        response = CompletionResponse.model_validate(data)
    except ValidationError:
        if budget:
            budget.note_parse_failure()
        raise
    finally:
        # A successful HTTP response has already spent a call. Invalid content
        # cannot return that slot; invalid usage leaves its token count unknown.
        if budget:
            budget.settle_call(
                usage.prompt_tokens, usage.completion_tokens, usage_known=usage_known
            )
    return completion_text(response), usage.model_dump()


def settle_embedding(data: dict[str, Any], budget: BudgetTracker | None) -> int:
    tokens = 0
    usage_known = False
    try:
        usage = data.get("usage") or {}
        tokens = int(usage.get("prompt_tokens", 0) or usage.get("total_tokens", 0))
        usage_known = _embedding_usage_known(usage)
    finally:
        # Index/vector validation happens after accounting, just as with chat.
        if budget:
            budget.record_embedding(tokens, usage_known=usage_known)
    return tokens


def _embedding_usage_known(usage: dict[str, Any]) -> bool:
    reported = usage.get("prompt_tokens") or usage.get("total_tokens", usage.get("prompt_tokens"))
    try:
        CompletionUsage.model_validate({"prompt_tokens": reported})
    except ValidationError:
        return False
    return True
