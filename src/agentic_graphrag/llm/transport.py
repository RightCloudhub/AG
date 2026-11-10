"""One authenticated JSON POST to an OpenAI-compatible endpoint."""

from __future__ import annotations

from typing import Any

import httpx

from agentic_graphrag.governance.execution import check_execution, execution_timeout
from agentic_graphrag.llm.http_transport import ProviderHttpPool, http_timeout
from agentic_graphrag.llm.responses import JSON_OBJECT


def post_json(
    path: str,
    payload: dict[str, Any],
    *,
    base_url: str,
    api_key: str,
    timeout_seconds: float,
    pool: ProviderHttpPool | None = None,
) -> dict[str, Any]:
    limit = execution_timeout(float(timeout_seconds))
    try:
        if pool is not None:
            return pool.post(path, payload, base_url=base_url, api_key=api_key, timeout=limit)
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        with httpx.Client(base_url=base_url, timeout=http_timeout(limit)) as client:
            resp = client.post(path, headers=headers, json=payload)
            resp.raise_for_status()
            return JSON_OBJECT.validate_python(resp.json())
    except httpx.TimeoutException:
        # A query deadline must bypass domain retry and answer-fallback handlers.
        check_execution()
        raise
