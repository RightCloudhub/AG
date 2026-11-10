"""Advance canonical intermediate plan facts with an attributed graph proof."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from agentic_graphrag.agent.frame_resolution import frame_anchors, frame_for_subquestion, match_edge
from agentic_graphrag.agent.options import CritiqueContext
from agentic_graphrag.core.evidence import Candidate

if TYPE_CHECKING:
    from agentic_graphrag.agent.critic import CriticResult

_PAST_STATE = re.compile(r"\b(?:was|were)\b", re.IGNORECASE)


def planned_critique(ctx: CritiqueContext) -> CriticResult | None:
    """A proof advances a pending plan; final/global sufficiency still needs the LLM."""
    if ctx.remaining_subquestions <= 0 or ctx.hop >= ctx.max_hops:
        return None
    proof = _graph_proof(ctx.sub_question, ctx.evidence)
    if proof is None:
        return None
    from agentic_graphrag.agent.critic import CriticAction, CriticResult, CriticScope

    candidate, answer = proof
    return CriticResult(
        action=CriticAction.SUFFICIENT,
        scope=CriticScope.SUB_QUESTION,
        rationale=f"[critic_tier=graph] attributed intermediate relation [{candidate.id}]",
        evidence_ids=[candidate.id],
        partial_answer=answer,
        sub_answered=True,
        global_answered=False,
    )


def _graph_proof(question: str, evidence: list[Candidate]) -> tuple[Candidate, str] | None:
    graph = [c for c in evidence if c.is_graph()]
    hits = _frame_matches(question, graph)
    # Conflicting endpoints require model review, even if one source is unattributed.
    if len({answer.strip().casefold() for _, answer in hits}) != 1:
        return None
    return next(((c, answer) for c, answer in hits if _attributed(c)), None)


def _frame_matches(question: str, graph: list[Candidate]) -> list[tuple[Candidate, str]]:
    anchors = frame_anchors(question, graph)
    if len(anchors) != 1 or _PAST_STATE.search(question):
        return []
    frame = frame_for_subquestion(question, anchors)
    if frame is None or frame.multi:
        return []
    matched = [(c, match_edge(frame, anchors[0], c)) for c in graph]
    return [(c, hit.answer) for c, hit in matched if hit is not None]


def _attributed(candidate: Candidate) -> bool:
    return any(
        (cite.doc_id or cite.chunk_id) and cite.span and cite.span.strip()
        for cite in candidate.citations
    )
