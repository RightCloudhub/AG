"""One authenticated JSON POST to an OpenAI-compatible endpoint."""

from __future__ import annotations

from typing import Any

import httpx

from agentic_graphrag.governance.budget import BudgetTracker
from agentic_graphrag.governance.execution import check_execution
from agentic_graphrag.governance.provider_usage import provider_call
from agentic_graphrag.llm.http_timeout import effective_http_timeout
from agentic_graphrag.llm.http_transport import ProviderHttpPool, decode_response, http_timeout


def post_json(
    path: str,
    payload: dict[str, Any],
    *,
    base_url: str,
    api_key: str,
    timeout_seconds: float,
    pool: ProviderHttpPool | None = None,
    budget: BudgetTracker | None = None,
    call_kind: str | None = None,
) -> dict[str, Any]:
    limit = effective_http_timeout(timeout_seconds, budget)
    kind = call_kind or ("embedding" if path == "/embeddings" else "chat")
    model_id = str(payload.get("model", ""))
    try:
        with provider_call(model_id, kind, payload=payload) as call:
            data = _dispatch_post(
                path,
                payload,
                base_url=base_url,
                api_key=api_key,
                limit=limit,
                pool=pool,
            )
            call.complete(data)
            return data
    except httpx.TimeoutException:
        # A query deadline must bypass domain retry and answer-fallback handlers.
        check_execution()
        if budget is not None:
            budget.check_deadline()
        raise


def _dispatch_post(
    path: str,
    payload: dict[str, Any],
    *,
    base_url: str,
    api_key: str,
    limit: float,
    pool: ProviderHttpPool | None,
) -> dict[str, Any]:
    if pool is not None:
        return pool.post(path, payload, base_url=base_url, api_key=api_key, timeout=limit)
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    with httpx.Client(base_url=base_url, timeout=http_timeout(limit)) as client:
        resp = client.post(path, headers=headers, json=payload)
        resp.raise_for_status()
        return decode_response(resp)
