"""Advance a synchronous query stream off the event loop (plan L-05).

Each pipeline step runs in a bounded worker pool, so a blocked step cannot stall
other requests or ``/healthz``. All steps share one copied context. A hop already
running cannot be interrupted, so on disconnect or timeout the query is cancelled
(no new dependency calls) and the iterator is closed when that step returns,
which settles its budget.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import Context, copy_context
from typing import Any

from agentic_graphrag.app.errors import SERVICE_UNAVAILABLE
from agentic_graphrag.app.stream_events import EVENT_ERROR
from agentic_graphrag.core.deadline import CANCEL_DISCONNECT, CANCEL_TIMEOUT, QueryDeadline

MAX_STREAM_WORKERS = 32
_STREAM_POOL = ThreadPoolExecutor(max_workers=MAX_STREAM_WORKERS, thread_name_prefix="agr-stream")
_DONE: Any = object()
Frame = tuple[str, dict[str, Any]]


async def bridge_events(events: Iterator[Frame], deadline: QueryDeadline) -> AsyncIterator[Frame]:
    """Yield frames from a sync iterator without blocking the loop, within the deadline."""
    context = copy_context()
    step: Future[Any] | None = None
    finished = False
    try:
        while True:
            step = _STREAM_POOL.submit(_advance, context, events)
            item = await _await_step(step, deadline)
            step = None
            if item is _DONE:
                finished = True
                return
            yield item
    except TimeoutError:
        deadline.cancel(CANCEL_TIMEOUT)
        yield EVENT_ERROR, _timeout_frame(deadline)
    finally:
        if not finished:
            # No-op after a timeout: the token keeps its first reason.
            deadline.cancel(CANCEL_DISCONNECT)
            _close_when_idle(events, context, step)


def _advance(context: Context, events: Iterator[Frame]) -> Any:
    return context.run(next, events, _DONE)


async def _await_step(step: Future[Any], deadline: QueryDeadline) -> Any:
    # shield: a timeout must not cancel the wrapped future, the step keeps running.
    return await asyncio.wait_for(asyncio.shield(asyncio.wrap_future(step)), deadline.remaining())


def _timeout_frame(deadline: QueryDeadline) -> dict[str, Any]:
    return {
        "code": SERVICE_UNAVAILABLE,
        "message": f"Query timed out after {deadline.total_seconds:g}s",
        "reason": CANCEL_TIMEOUT,
    }


def _close_when_idle(events: Iterator[Frame], context: Context, step: Future[Any] | None) -> None:
    def close(_done: object = None) -> None:
        closer = getattr(events, "close", None)
        if closer is not None:
            context.run(closer)

    if step is None or step.done():
        _STREAM_POOL.submit(close)
    else:
        step.add_done_callback(close)
