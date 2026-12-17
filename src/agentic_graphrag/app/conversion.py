"""Convert to Deep: validate the fast source and claim one child run (plan L-09).

Missing, expired, cross-tenant and audit-less sources share one 404, so a
caller cannot probe other tenants' query IDs. The client's answer text is never
evidence; source evidence is reused only while the index generation is unchanged.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from agentic_graphrag.app.cache_identity import configuration_identity
from agentic_graphrag.app.contracts import QueryRequest
from agentic_graphrag.app.conversion_store import (
    ClaimOutcome,
    ConversionClaim,
    ConversionKey,
    ConversionStore,
)
from agentic_graphrag.app.errors import INVALID_INPUT, ApiError
from agentic_graphrag.app.query_exec import current_generation
from agentic_graphrag.config import runtime_dir
from agentic_graphrag.core.enums import QueryRoute
from agentic_graphrag.core.evidence import Candidate, CandidateSource
from agentic_graphrag.core.ports.visibility import filter_visible_candidates
from agentic_graphrag.core.reasoning import QueryStatus
from agentic_graphrag.retrieval.cache import normalize_query_key

if TYPE_CHECKING:
    from agentic_graphrag.app.query_service import QueryService

CONFLICT = "CONFLICT"
NOT_FOUND = "NOT_FOUND"
_COMPLETED_STATUSES = frozenset({QueryStatus.ANSWERED.value, QueryStatus.PARTIAL.value})
_CONFLICT_MESSAGES = {
    ClaimOutcome.IN_PROGRESS: "Conversion already in progress",
    ClaimOutcome.FAILED: "Conversion failed; retry with a new Idempotency-Key",
    ClaimOutcome.PAYLOAD_CONFLICT: "Idempotency-Key reused with a different payload",
}


@dataclass(frozen=True)
class ConversionTicket:
    """A claimed conversion: run it, or return ``stored`` without new spend."""

    store: ConversionStore
    key: ConversionKey
    source_query_id: str
    child_query_id: str
    seed_evidence: tuple[Candidate, ...] = ()
    stored: dict[str, Any] | None = None

    def complete(self, result: dict[str, Any]) -> None:
        self.store.complete(self.key, result)

    def fail(self) -> None:
        self.store.fail(self.key)

    def metadata(self) -> dict[str, object]:
        return {"source_query_id": self.source_query_id, "verified": True}


def conversion_store(svc: QueryService) -> ConversionStore:
    """Process-wide store; the boot ID distinguishes runs left by an earlier process."""
    root = svc.parent or svc
    store = root.conversions
    if store is None:
        cfg = root.cfg.query_tiers.conversion
        store = ConversionStore(
            runtime_dir(root.cfg) / cfg.store_file, ttl_hours=cfg.idempotency_ttl_hours
        )
        root.conversions = store
    return store


def begin_conversion(
    svc: QueryService,
    req: QueryRequest,
    *,
    tenant_id: str,
    user_id: str,
    idempotency_key: str | None,
) -> ConversionTicket | None:
    """Validate and claim, or None for an ordinary query. Raises the 4xx contract."""
    if req.source_query_id is None:
        return None
    if not (idempotency_key or "").strip():
        raise ApiError(INVALID_INPUT, "Idempotency-Key is required", status_code=422)
    source = _visible_source(svc, req.source_query_id, tenant_id)
    _require_completed_fast(source, req)
    store = conversion_store(svc)
    key = ConversionKey(tenant_id, user_id, str(idempotency_key).strip())
    claim = store.claim(key, _payload_hash(svc, req), str(uuid4()))
    _raise_on_conflict(claim)
    stored = claim.result if claim.outcome is ClaimOutcome.COMPLETED else None
    return ConversionTicket(
        store=store,
        key=key,
        source_query_id=req.source_query_id,
        child_query_id=claim.child_query_id,
        seed_evidence=_reusable_evidence(svc, source, tenant_id),
        stored=stored,
    )


def _visible_source(svc: QueryService, query_id: str, tenant_id: str) -> dict[str, Any]:
    row = svc.audit_store.get_for_tenant(query_id, tenant_id) if svc.audit_store else None
    if row is None:
        raise ApiError(NOT_FOUND, "Source query not found", status_code=404)
    return row


def _require_completed_fast(source: dict[str, Any], req: QueryRequest) -> None:
    if source.get("route") != QueryRoute.FAST_PATH.value:
        raise ApiError(INVALID_INPUT, "Source query is not a fast answer", status_code=422)
    if source.get("status") not in _COMPLETED_STATUSES:
        raise ApiError(INVALID_INPUT, "Source query is not completed", status_code=422)
    if normalize_query_key(str(source.get("question") or "")) != normalize_query_key(req.question):
        raise ApiError(INVALID_INPUT, "Question does not match the source", status_code=422)


def _payload_hash(svc: QueryService, req: QueryRequest) -> str:
    payload = {
        **req.model_dump(mode="json"),
        "question": normalize_query_key(req.question),
        "configuration": configuration_identity(svc.cfg, allow_llm=svc.allow_llm),
        "enable_triage": svc.enable_triage,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _raise_on_conflict(claim: ConversionClaim) -> None:
    message = _CONFLICT_MESSAGES.get(claim.outcome)
    if message is not None:
        raise ApiError(
            CONFLICT,
            message,
            status_code=409,
            details={"child_query_id": claim.child_query_id, "state": claim.outcome.value},
        )


def _reusable_evidence(
    svc: QueryService, source: dict[str, Any], tenant_id: str
) -> tuple[Candidate, ...]:
    meta = source.get("metadata") or {}
    execution = meta.get("execution") or {}
    generation = execution.get("index_generation")
    if not generation or generation != current_generation(svc, tenant_id):
        return ()
    rows = meta.get("evidence") or []
    candidates = [_candidate(row) for row in rows if _versioned(row)]
    return tuple(filter_visible_candidates(candidates, svc.bundle.visibility, tenant_id))


def _versioned(row: dict[str, Any]) -> bool:
    citations = row.get("citations") or []
    return (
        bool(citations)
        and not row.get("truncated")
        and all(
            c.get("doc_id")
            and c.get("chunk_id")
            and c.get("doc_version")
            and c.get("chunk_revision")
            for c in citations
        )
    )


def _candidate(row: dict[str, Any]) -> Candidate:
    candidate = Candidate.model_validate({"source": CandidateSource.FUSION.value, **row})
    candidate.metadata = {**candidate.metadata, "inherited_from_source": True}
    return candidate
