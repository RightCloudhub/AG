"""Request-scoped visibility, copied with the query context into worker threads."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from agentic_graphrag.core.evidence import Candidate
from agentic_graphrag.core.ports.visibility import ChunkVisibility, filter_visible_candidates


@dataclass(frozen=True)
class EvidenceScope:
    visibility: ChunkVisibility
    tenant_id: str
    generation: int

    def filter(self, evidence: list[Candidate]) -> list[Candidate]:
        if self.visibility.generation(self.tenant_id) != self.generation:
            return []
        return filter_visible_candidates(evidence, self.visibility, self.tenant_id)


_scope: ContextVar[EvidenceScope | None] = ContextVar("evidence_visibility", default=None)


@contextmanager
def evidence_scope(scope: EvidenceScope) -> Iterator[None]:
    token = _scope.set(scope)
    try:
        yield
    finally:
        _scope.reset(token)


def current_evidence(evidence: list[Candidate]) -> list[Candidate]:
    scope = _scope.get()
    return scope.filter(evidence) if scope is not None else evidence
