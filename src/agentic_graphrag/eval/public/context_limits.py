"""Shared input-token and generation-output limits for the internal benchmark arms."""

from typing import Any

from agentic_graphrag.knowledge.tokenizer import get_tokenizer

MESSAGE_OVERHEAD = 4
REPLY_OVERHEAD = 3
DEFAULT_OUTPUT_TOKENS = 2048


def bounded_payload(payload: dict[str, Any], *, context_tokens: int) -> dict[str, Any]:
    messages = payload["messages"]
    count = sum(get_tokenizer().count(m["content"]) + MESSAGE_OVERHEAD for m in messages)
    count += REPLY_OVERHEAD
    if count > context_tokens:
        raise ValueError("benchmark input-context token limit exceeded")
    return {**payload, "max_tokens": min(DEFAULT_OUTPUT_TOKENS, context_tokens - count or 1)}
