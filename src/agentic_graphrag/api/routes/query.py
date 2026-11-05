"""POST /v1/query and /v1/query/stream (FR-API-01/02)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from agentic_graphrag.api.envelope import MetaBody, ok
from agentic_graphrag.api.rbac import Role, require_role
from agentic_graphrag.api.routes.deps import principal, service
from agentic_graphrag.api.sse import format_sse
from agentic_graphrag.api.sse_admission import admit_stream
from agentic_graphrag.api.sse_bridge import bridge_events
from agentic_graphrag.app.contracts import QueryRequest
from agentic_graphrag.app.errors import ApiError
from agentic_graphrag.app.query_entry import IDEMPOTENCY_HEADER
from agentic_graphrag.app.retrieval_test import RetrievalTestRequest, run_retrieval_test
from agentic_graphrag.core.json_types import JsonObject

router = APIRouter(prefix="/v1", tags=["query"])


@router.post("/query")
def post_query(body: QueryRequest, request: Request) -> JsonObject:
    request_id = request.headers.get("x-request-id") or str(uuid4())
    meta = MetaBody(request_id=request_id)
    tenant_id, user_id = principal(request)
    try:
        result = service(request).run_query(
            body,
            tenant_id=tenant_id,
            user_id=user_id,
            idempotency_key=request.headers.get(IDEMPOTENCY_HEADER),
        )
        # Surface degraded channels on the envelope too (O-9): a caller that
        # ignores data.degraded_channels still sees the run was not clean.
        meta.degraded_channels = result.degraded_channels
        return ok(result.model_dump(mode="json"), meta=meta)
    except ApiError as exc:
        exc.details = {**(exc.details or {}), "request_id": request_id}
        raise


@router.post(
    "/retrieval/test",
    dependencies=[Depends(require_role(Role.ADMIN, Role.OPERATOR))],
)
def post_retrieval_test(body: RetrievalTestRequest, request: Request) -> JsonObject:
    """Side-by-side channel, RRF and rerank results; read-only, no generation (R-03)."""
    tenant_id, user_id = principal(request)
    return ok(run_retrieval_test(service(request), body, tenant_id=tenant_id, user_id=user_id))


@router.post("/query/stream")
async def post_query_stream(body: QueryRequest, request: Request) -> StreamingResponse:
    """SSE stream: thinking → triage → sub_question → hop_done → answer."""
    tenant_id, user_id = principal(request)
    # Validation runs here so a rejected conversion is a real 4xx, not an SSE frame.
    svc = service(request)
    events, deadline = await admit_stream(
        svc,
        body,
        tenant_id=tenant_id,
        user_id=user_id,
        idempotency_key=request.headers.get(IDEMPOTENCY_HEADER),
    )

    async def gen() -> AsyncIterator[str]:
        async for etype, payload in bridge_events(events, deadline):
            yield format_sse(etype, payload)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
