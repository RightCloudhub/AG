"""Fast Answer tier: hybrid retrieval → RRF → rerank → one synthesis pass (plan L-01/L-02).

Released only when the existing evidence/citation validation passes; weak
evidence, failed validation, a partial/no answer or an exhausted fast work
budget hands the attempt to Deep Reasoning with its evidence and spend.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from uuid import uuid4

from agentic_graphrag.agent.executor import Executor
from agentic_graphrag.agent.retrieval_run import RetrievalSpec, Visibility, run_retrieval
from agentic_graphrag.config_query import FastRerankMode, FastTierConfig
from agentic_graphrag.core.constants import MILLISECONDS_PER_SECOND
from agentic_graphrag.core.deadline import QueryDeadline, phase_deadline, phase_remaining
from agentic_graphrag.core.enums import QueryRoute, RetrievalTool, StepAction
from agentic_graphrag.core.evidence import Candidate
from agentic_graphrag.core.ports.llm import LLMClient, Tier
from agentic_graphrag.core.reasoning import (
    QueryStatus,
    ReasoningChain,
    ReasoningStep,
    ToolCallTrace,
)
from agentic_graphrag.generation.answer import generate_answer
from agentic_graphrag.generation.confidence import grade_confidence
from agentic_graphrag.governance.budget import BudgetTracker, PhaseDeadlineExceeded
from agentic_graphrag.retrieval.fusion import Reranker
from agentic_graphrag.retrieval.rerankers import LexicalReranker
from agentic_graphrag.retrieval.snapshot import RetrievalSnapshot

ESCALATE_WEAK_EVIDENCE = "weak_evidence"
ESCALATE_INVALID_CLAIMS = "invalid_claims"
ESCALATE_INCOMPLETE = "incomplete_answer"
ESCALATE_BUDGET = "fast_budget_exhausted"
_RELEASE_STATUSES = frozenset({QueryStatus.ANSWERED})
HIT_ID_PREVIEW = 20


@dataclass(frozen=True)
class FastRequest:
    question: str
    executor: Executor
    llm: LLMClient | None
    config: FastTierConfig
    allow_llm: bool = True
    budget: BudgetTracker | None = None
    deadline: QueryDeadline | None = None
    tenant_id: str | None = None
    query_id: str | None = None
    triage_meta: dict[str, object] = field(default_factory=dict)
    visibility: Visibility | None = None


@dataclass(frozen=True)
class FastAttempt:
    """Outcome of one fast attempt; ``escalation_reason`` empty means release."""

    chain: ReasoningChain
    candidates: list[Candidate]
    snapshot: RetrievalSnapshot
    escalation_reason: str = ""
    phase_ms: dict[str, int] = field(default_factory=dict)


def fast_reranker(executor: Executor, mode: FastRerankMode) -> tuple[Reranker | None, str]:
    """The fast tier pins its reranker: configured one, else deterministic lexical."""
    if mode is FastRerankMode.NONE:
        return None, "none"
    if mode is FastRerankMode.CONFIGURED and executor.reranker is not None:
        return executor.reranker, type(executor.reranker).__name__
    return LexicalReranker(), "lexical"


def run_fast_attempt(req: FastRequest) -> FastAttempt:
    started = time.perf_counter()
    with phase_deadline(
        req.config.soft_deadline_ms / MILLISECONDS_PER_SECOND,
        parent=req.deadline,
        started_at=req.deadline.started_at if req.deadline else None,
    ):
        attempt = _run_with_budget(req, started)
    _apply_budget(attempt.chain, req.budget)
    return attempt


def _run_with_budget(req: FastRequest, started: float) -> FastAttempt:
    chain = _new_chain(req)
    if _budget_exhausted():
        return _attempt(
            chain,
            RetrievalSnapshot(query=req.question),
            ESCALATE_BUDGET,
            retrieval_ms=0,
            total_started=started,
        )
    reranker, kind = fast_reranker(req.executor, req.config.rerank)
    spec = RetrievalSpec(
        query=req.question,
        top_k=req.config.channel_top_k,
        final_k=req.config.context_top_k,
        rrf_k=req.executor.fusion_k,
        reranker=reranker,
        rerank_kind=kind,
    )
    snapshot = run_retrieval(req.executor, spec, tenant_id=req.tenant_id, visibility=req.visibility)
    retrieval_ms = _ms_since(started)
    chain.steps.append(_fast_step(req.question, snapshot))
    candidates = list(snapshot.final)
    early = _early_escalation(req, candidates)
    if early:
        return _attempt(chain, snapshot, early, retrieval_ms=retrieval_ms, total_started=started)
    try:
        chain = _compose(req, chain, candidates)
        reason = ESCALATE_BUDGET if _budget_exhausted() else _post_escalation(chain)
    except PhaseDeadlineExceeded:
        chain.honest_fallback("fast work budget exhausted")
        reason = ESCALATE_BUDGET
    return _attempt(chain, snapshot, reason, retrieval_ms=retrieval_ms, total_started=started)


def _early_escalation(req: FastRequest, candidates: list[Candidate]) -> str:
    if _budget_exhausted():
        return ESCALATE_BUDGET
    if len(candidates) < req.config.min_evidence:
        return ESCALATE_WEAK_EVIDENCE
    return ""


def _budget_exhausted() -> bool:
    remaining = phase_remaining()
    return remaining is not None and remaining <= 0


def _compose(
    req: FastRequest, chain: ReasoningChain, candidates: list[Candidate]
) -> ReasoningChain:
    chain = generate_answer(
        chain,
        candidates,
        req.llm,
        conclusions="",
        guardrail_status="fast_path",
        allow_llm=req.allow_llm and req.llm is not None,
        tier=Tier.LIGHT,
        single_pass=True,
    )
    chain.metadata = {
        **(chain.metadata or {}),
        "confidence": grade_confidence(chain, candidates),
    }
    return chain


def _post_escalation(chain: ReasoningChain) -> str:
    meta = chain.metadata or {}
    if meta.get("synthesis_validation_failed"):
        return ESCALATE_INVALID_CLAIMS
    if chain.status not in _RELEASE_STATUSES:
        return ESCALATE_INCOMPLETE
    return ""


def _attempt(
    chain: ReasoningChain,
    snapshot: RetrievalSnapshot,
    reason: str,
    *,
    retrieval_ms: int,
    total_started: float,
) -> FastAttempt:
    total_ms = _ms_since(total_started)
    chain.cost.latency_ms = total_ms
    phases = {"fast_retrieval_ms": retrieval_ms, "fast_total_ms": total_ms}
    chain.metadata = {
        **(chain.metadata or {}),
        "fast_tier": {
            "rerank": snapshot.rerank.model_dump(mode="json"),
            "unavailable_channels": snapshot.unavailable_channels(),
            "escalation_reason": reason,
            **phases,
        },
    }
    return FastAttempt(
        chain=chain,
        candidates=list(snapshot.final),
        snapshot=snapshot,
        escalation_reason=reason,
        phase_ms=phases,
    )


def _new_chain(req: FastRequest) -> ReasoningChain:
    chain = ReasoningChain(
        question=req.question, route=QueryRoute.FAST_PATH, query_id=req.query_id or str(uuid4())
    )
    if req.triage_meta:
        chain.metadata = {**(chain.metadata or {}), "triage": dict(req.triage_meta)}
    return chain


def _fast_step(question: str, snapshot: RetrievalSnapshot) -> ReasoningStep:
    traces = [
        ToolCallTrace(
            tool=_channel_tool(run.channel),
            reason=f"fast tier {run.channel} ({run.status})",
            args={"query": question},
            hits=[h.id for h in run.hits[:HIT_ID_PREVIEW]],
        )
        for run in snapshot.channels
    ]
    return ReasoningStep(
        hop=1,
        sub_question=question,
        tool_calls=traces,
        evidence_ids=[c.id for c in snapshot.final[:HIT_ID_PREVIEW]],
        conclusion="",
        critic_action=StepAction.FAST_PATH,
    )


def _channel_tool(channel: str) -> RetrievalTool:
    if channel == "fulltext":
        return RetrievalTool.FULLTEXT_SEARCH
    if channel == "graph":
        return RetrievalTool.GRAPH_NEIGHBORS
    return RetrievalTool.VECTOR_SEARCH


def _apply_budget(chain: ReasoningChain, budget: BudgetTracker | None) -> None:
    if not budget:
        return
    snap = budget.snapshot()
    chain.cost.llm_calls = snap["llm_calls"]
    chain.cost.tokens = snap["total_tokens"]
    chain.cost.prompt_tokens = snap["prompt_tokens"]
    chain.cost.completion_tokens = snap["completion_tokens"]


def _ms_since(started: float) -> int:
    return int((time.perf_counter() - started) * MILLISECONDS_PER_SECOND)
