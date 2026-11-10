"""Bind retrieved graph context for entities named in cited source fragments."""

from __future__ import annotations

import re
from collections.abc import Iterable

from agentic_graphrag.core.evidence import Candidate
from agentic_graphrag.core.evidence_prompt import evidence_text
from agentic_graphrag.core.reasoning import Claim

MAX_SOURCE_CONTEXT_EDGES = 2


def bind_source_context(claims: list[Claim], evidence: list[Candidate]) -> None:
    """Add existing edges connecting a cited fragment's entities to its graph endpoints.

    This supplies the verifier with a product-to-manufacturer edge, for example,
    when a cited supplier source names the product. It retrieves no new facts and
    leaves the existing citation and entailment gates responsible for support.
    """
    by_id = {candidate.id: candidate for candidate in evidence}
    for claim in claims:
        added = _additional_ids(claim.evidence_ids, by_id, evidence)
        claim.evidence_ids.extend(added[:MAX_SOURCE_CONTEXT_EDGES])


def _additional_ids(
    identifiers: list[str], by_id: dict[str, Candidate], evidence: list[Candidate]
) -> list[str]:
    known = set(identifiers)
    covered = {
        name
        for identifier in identifiers
        if identifier in by_id
        for name in _endpoints(by_id[identifier])
    }
    added: list[str] = []
    for identifier in identifiers:
        cited = by_id.get(identifier)
        if cited is None:
            continue
        for context_id in _context_ids(cited, evidence, covered=covered):
            if context_id not in known:
                known.add(context_id)
                added.append(context_id)
    return added


def _context_ids(
    cited: Candidate, evidence: list[Candidate], *, covered: set[str]
) -> Iterable[str]:
    endpoints = _endpoints(cited)
    source = evidence_text(cited, content_chars=0).replace("\nSource: ", "\n")
    if not endpoints or not source:
        return
    for candidate in evidence:
        context = _endpoints(candidate)
        introduced = context - covered
        if context & endpoints and introduced and all(_mentions(source, n) for n in introduced):
            yield candidate.id


def _endpoints(candidate: Candidate) -> set[str]:
    if not candidate.is_graph() or candidate.structured.get("kind") != "neighbor":
        return set()
    head = candidate.structured.get("head")
    tail = candidate.structured.get("tail")
    if not isinstance(head, str) or not isinstance(tail, str) or not head or not tail:
        return set()
    relation = candidate.structured.get("relation")
    return {head.casefold(), tail.casefold()} if isinstance(relation, str) and relation else set()


def _mentions(source: str, name: str) -> bool:
    return bool(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", source, re.IGNORECASE))
