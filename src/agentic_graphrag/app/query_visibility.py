"""The final visibility check orders answer release against document mutations."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agentic_graphrag.app.query_exec import QueryExecution, current_generation
from agentic_graphrag.core.evidence import Candidate
from agentic_graphrag.core.evidence_scope import EvidenceScope
from agentic_graphrag.core.ports.visibility import filter_visible_candidates
from agentic_graphrag.core.reasoning import ReasoningChain

if TYPE_CHECKING:
    from agentic_graphrag.app.query_service import QueryService

_RELEASE_METADATA = (
    "execution",
    "conversion",
    "tenant_id",
    "user_id",
    "query_id",
    "request_id",
    "kb_id",
    "snapshot",
    "model_revisions",
    "prompt_versions",
)


def query_scope(svc: QueryService, execution: QueryExecution) -> EvidenceScope:
    return EvidenceScope(
        svc.bundle.visibility, execution.tenant_id, int(execution.index_generation.split(":")[-1])
    )


def chain_is_current(svc: QueryService, execution: QueryExecution, chain: ReasoningChain) -> bool:
    if chain.metadata.get("execution", {}).get("engine") == "direct":
        return True
    if current_generation(svc, execution.tenant_id) != execution.index_generation:
        return False
    rows = chain.metadata.get("evidence") or []
    evidence = [Candidate.model_validate(row) for row in rows]
    visible = filter_visible_candidates(evidence, svc.bundle.visibility, execution.tenant_id)
    return visible == evidence and (
        current_generation(svc, execution.tenant_id) == execution.index_generation
    )


def enforce_release(svc: QueryService, execution: QueryExecution, chain: ReasoningChain) -> None:
    """Return an explicit no-answer if the query's index changed; never relabel old evidence.

    A result validated here is a historical snapshot after this point. Cache writes
    use the generation captured before retrieval, so a later mutation cannot make
    this result look current to the next request.
    """
    if chain_is_current(svc, execution, chain):
        return
    chain.honest_fallback("knowledge changed during this query; retry against the current index")
    chain.claims = []
    chain.steps = []
    chain.explored_paths = []
    chain.metadata = {k: chain.metadata[k] for k in _RELEASE_METADATA if k in chain.metadata}
    chain.metadata.update(visibility_changed=True, evidence=[])
