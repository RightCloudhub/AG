"""Admit SSE off the event loop; late iterators still release conversion tickets."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from agentic_graphrag.app.contracts import QueryRequest
from agentic_graphrag.app.query_agent import timeout_error
from agentic_graphrag.app.query_boundary import new_deadline
from agentic_graphrag.app.query_entry import Events, open_query_stream
from agentic_graphrag.core.deadline import CANCEL_DISCONNECT, CANCEL_TIMEOUT, QueryDeadline

if TYPE_CHECKING:
    from agentic_graphrag.app.query_service import QueryService


async def admit_stream(
    svc: QueryService,
    body: QueryRequest,
    *,
    tenant_id: str,
    user_id: str,
    idempotency_key: str | None = None,
    query_id: str | None = None,
) -> tuple[Events, QueryDeadline]:
    deadline = new_deadline(svc, body)
    task = asyncio.create_task(
        asyncio.to_thread(
            open_query_stream,
            svc,
            body,
            tenant_id=tenant_id,
            user_id=user_id,
            idempotency_key=idempotency_key,
            deadline=deadline,
            query_id=query_id,
        )
    )
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout=deadline.remaining())
    except TimeoutError as exc:
        deadline.cancel(CANCEL_TIMEOUT)
        _close_late(task)
        raise timeout_error(deadline.total_seconds) from exc
    except asyncio.CancelledError:
        deadline.cancel(CANCEL_DISCONNECT)
        _close_late(task)
        raise


def _close_late(task: asyncio.Task[tuple[Events, QueryDeadline]]) -> None:
    loop = asyncio.get_running_loop()

    def discard(done: asyncio.Task[tuple[Events, QueryDeadline]]) -> None:
        try:
            events, _deadline = done.result()
            closer = getattr(events, "close", None)
            if closer is not None:
                closer()
        except (Exception, asyncio.CancelledError):
            # Admission failed/cancelled; it owns rollback of any opened ticket.
            pass

    task.add_done_callback(lambda done: loop.run_in_executor(None, discard, done))
