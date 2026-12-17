"""Query entry points: ordinary runs and Convert-to-Deep children (plan L-09)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from agentic_graphrag.app.contracts import QueryRequest, QueryResultData
from agentic_graphrag.app.conversion import ConversionTicket, begin_conversion
from agentic_graphrag.app.query_boundary import check_active, new_deadline, run_bounded
from agentic_graphrag.app.query_exec import QueryExecution, start_execution
from agentic_graphrag.app.query_run import execute_run_query, run_execution
from agentic_graphrag.app.stream_events import EVENT_ANSWER
from agentic_graphrag.app.wiring import _chain_to_data
from agentic_graphrag.core.deadline import QueryDeadline
from agentic_graphrag.core.reasoning import ReasoningChain

if TYPE_CHECKING:
    from agentic_graphrag.app.query_service import QueryService

IDEMPOTENCY_HEADER = "idempotency-key"
Events = Iterator[tuple[str, dict[str, Any]]]


def run_query_entry(
    svc: QueryService,
    req: QueryRequest,
    *,
    tenant_id: str,
    user_id: str,
    idempotency_key: str | None = None,
) -> QueryResultData:
    return run_bounded(
        svc,
        req,
        lambda: _run_query_entry(
            svc, req, tenant_id=tenant_id, user_id=user_id, idempotency_key=idempotency_key
        ),
    )


def _run_query_entry(
    svc: QueryService,
    req: QueryRequest,
    *,
    tenant_id: str,
    user_id: str,
    idempotency_key: str | None,
) -> QueryResultData:
    ticket = begin_conversion(
        svc, req, tenant_id=tenant_id, user_id=user_id, idempotency_key=idempotency_key
    )
    if ticket is None:
        return execute_run_query(svc, req, tenant_id=tenant_id, user_id=user_id)
    if ticket.stored is not None:
        return _chain_to_data(ReasoningChain.model_validate(ticket.stored))
    try:
        execution = _child_execution(svc, req, ticket, tenant_id=tenant_id, user_id=user_id)
        chain = run_execution(svc, execution)
    except Exception:
        ticket.fail()
        raise
    ticket.complete(chain.model_dump(mode="json"))
    return _chain_to_data(chain)


def open_query_stream(
    svc: QueryService,
    req: QueryRequest,
    *,
    tenant_id: str,
    user_id: str,
    idempotency_key: str | None = None,
    deadline: QueryDeadline | None = None,
    query_id: str | None = None,
) -> tuple[Events, QueryDeadline]:
    """Events plus the query's deadline, for the nonblocking SSE bridge (plan L-05)."""
    from agentic_graphrag.app.knowledge_scope import prepare_query_service

    deadline = deadline or new_deadline(svc, req)
    if req.source_query_id is None:
        return _deferred_stream(
            svc,
            req,
            tenant_id=tenant_id,
            user_id=user_id,
            deadline=deadline,
            query_id=query_id or str(uuid4()),
        ), deadline
    prepared = prepare_query_service(svc, req, tenant_id=tenant_id)
    ticket = begin_conversion(
        prepared, req, tenant_id=tenant_id, user_id=user_id, idempotency_key=idempotency_key
    )
    assert ticket is not None
    if deadline.stop_reason():
        if ticket.stored is None:
            ticket.fail()
        check_active(deadline)
    events = _deferred_stream(
        prepared,
        req,
        tenant_id=tenant_id,
        user_id=user_id,
        deadline=deadline,
        ticket=ticket,
        query_id=ticket.child_query_id,
    )
    return events if ticket.stored is not None else _tracked(events, ticket), deadline


def _deferred_stream(
    svc: QueryService,
    req: QueryRequest,
    *,
    tenant_id: str,
    user_id: str,
    deadline: QueryDeadline,
    ticket: ConversionTicket | None = None,
    query_id: str | None = None,
) -> Events:
    from agentic_graphrag.app.knowledge_scope import prepare_query_service
    from agentic_graphrag.app.query_stream import ACCEPTED_TEXT, STAGE_ACCEPTED, stream_execution
    from agentic_graphrag.app.stream_events import EVENT_THINKING

    resolved_id = (ticket.child_query_id if ticket else None) or query_id or str(uuid4())
    first_progress = deadline.elapsed_ms()
    yield EVENT_THINKING, {"query_id": resolved_id, "stage": STAGE_ACCEPTED, "text": ACCEPTED_TEXT}
    if ticket is not None and ticket.stored is not None:
        yield EVENT_ANSWER, ticket.stored
        return
    if svc.knowledge_base is None:
        svc = prepare_query_service(svc, req, tenant_id=tenant_id)
    execution = start_execution(
        svc,
        req,
        tenant_id=tenant_id,
        user_id=user_id,
        deadline=deadline,
        query_id=resolved_id,
        seed_evidence=ticket.seed_evidence if ticket else (),
        conversion=ticket.metadata() if ticket else None,
    )
    execution.marks["first_progress_ms"] = first_progress
    yield from stream_execution(svc, execution, progress_sent=True)


def _child_execution(
    svc: QueryService,
    req: QueryRequest,
    ticket: ConversionTicket,
    *,
    tenant_id: str,
    user_id: str,
) -> QueryExecution:
    return start_execution(
        svc,
        req,
        tenant_id=tenant_id,
        user_id=user_id,
        query_id=ticket.child_query_id,
        seed_evidence=ticket.seed_evidence,
        conversion=ticket.metadata(),
    )


def _tracked(events: Events, ticket: ConversionTicket) -> Events:
    return ConversionEvents(events, ticket)


class ConversionEvents(Iterator[tuple[str, dict[str, Any]]]):
    """Close also fails a conversion whose iterator was never advanced."""

    def __init__(self, events: Events, ticket: ConversionTicket) -> None:
        self.events, self.ticket = events, ticket
        self.answered = False

    def __next__(self) -> tuple[str, dict[str, Any]]:
        try:
            etype, payload = next(self.events)
            if etype == EVENT_ANSWER:
                self.ticket.complete(payload)
                self.answered = True
            return etype, payload
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        closer = getattr(self.events, "close", None)
        try:
            if closer is not None:
                closer()
        finally:
            if not self.answered:
                self.ticket.fail()
