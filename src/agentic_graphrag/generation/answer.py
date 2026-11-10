"""Answer generation with citation binding and honest fallback (FR-AN-01 / P2-AG-05).

Key rules:
- every factual claim must bind to retrieved evidence ids
- uncited assertions are intercepted (regenerate once, then honest fallback)
- offline path lives in ``offline_answer.py`` to keep this module under the size budget
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from agentic_graphrag.config import load_prompt
from agentic_graphrag.core.constants import PROMPT_SYSTEM_HEADER, PROMPT_USER_HEADER
from agentic_graphrag.core.enums import LLMRole, MessageRole, PromptName, RetrievalChannel
from agentic_graphrag.core.evidence import Candidate
from agentic_graphrag.core.evidence_prompt import EvidencePrompt
from agentic_graphrag.core.models import ModelRole
from agentic_graphrag.core.ports.llm import CircuitControlledClient, LLMClient, Message, Tier
from agentic_graphrag.core.reasoning import Claim, QueryStatus, ReasoningChain
from agentic_graphrag.generation.answer_fallback import _offline_or_abstain
from agentic_graphrag.generation.citation_context import bind_source_context

# Re-export for older imports / tests
from agentic_graphrag.generation.citations import (
    claims_have_citations,  # noqa: F401
    filter_claim_evidence_ids,
    validate_answered_claims,
)
from agentic_graphrag.generation.entailment import REPAIR_HINTS as ENTAILMENT_REPAIR_HINTS
from agentic_graphrag.generation.entailment import judge_claims
from agentic_graphrag.generation.evidence_catalog import (  # noqa: F401 — re-exported
    EVIDENCE_CATALOG_LIMIT,
    EVIDENCE_CONTENT_CHARS,
    _attach_evidence_catalog,
    _catalog_entry,
)
from agentic_graphrag.generation.verdict import report_gap
from agentic_graphrag.llm.roles import for_role
from agentic_graphrag.llm.structured import complete_structured
from agentic_graphrag.observability.degradation import REASON_LLM_UNAVAILABLE, record_degradation


class AnswerPayload(BaseModel):
    answer: str
    status: QueryStatus
    claims: list[Claim] = Field(default_factory=list)
    missing_info: list[str] = Field(default_factory=list)


# Keyed by the exact reasons ``validate_answered_claims`` returns. The regenerate
# pass costs a second STRONG call, so it must be told what actually failed: the
# previous generic "add evidence_ids" text could never repair a lexical-support
# failure, which made the retry deterministic waste (docs/design/BUSINESS_LOGIC.md BL-02).
_REPAIR_HINTS: dict[str, str] = {
    "no claims": (
        "Your previous answer carried no claims at all. Split the answer into short "
        "factual claims and bind each one to the evidence it rests on."
    ),
    "claim missing evidence_ids": (
        "One or more claims had an empty evidence_ids list. Every claim MUST cite at "
        "least one bracketed id from the evidence list above."
    ),
    "claim evidence_ids not in retrieved set": (
        "One or more claims cited an id that does not appear in the evidence list. Use "
        "ONLY the bracketed ids shown above, verbatim; never invent an id."
    ),
    "claim text not supported by cited evidence content": (
        "One or more claims cited evidence whose text does not state what the claim "
        "asserts — the ids were valid but the content did not match. Restate each claim "
        "in the wording of the evidence you cite, naming the exact entity that evidence "
        "points to, and do not lean on an edge that asserts a different relation. If no "
        "evidence states it, drop the claim and lower status to partial or no_answer."
    ),
}
_REPAIR_HINTS.update(ENTAILMENT_REPAIR_HINTS)
_DEFAULT_REPAIR_HINT = "Re-ground every claim in the evidence above, citing ids exactly as shown."
_ANSWER_EVIDENCE_CHARS = 500


def _repair_instruction(reason: str) -> str:
    hint = _REPAIR_HINTS.get(reason, _DEFAULT_REPAIR_HINT)
    return f"\n\nIMPORTANT — your previous answer was rejected ({reason}). {hint}"


def _split(text: str) -> tuple[str, str]:
    if PROMPT_SYSTEM_HEADER in text and PROMPT_USER_HEADER in text:
        parts = text.split(PROMPT_USER_HEADER, 1)
        return parts[0].replace(PROMPT_SYSTEM_HEADER, "", 1).strip(), parts[1].strip()
    return "You generate grounded answers.", text


def _apply_payload(
    chain: ReasoningChain,
    payload: AnswerPayload,
    evidence: list[Candidate],
    *,
    llm: LLMClient | None = None,
) -> tuple[ReasoningChain | None, str]:
    """Apply a validated payload.

    Returns ``(chain, "")`` on success and ``(None, reason)`` when the citation
    gate rejects it — the caller needs that reason to build a repair hint that
    can actually fix the failure (BL-02), so it is reported, not recomputed.
    """
    if payload.status == QueryStatus.NO_ANSWER:
        chain.honest_fallback(payload.answer or "model reported no answer")
        return chain, ""

    # Clean unknown ids, then validate
    claims = filter_claim_evidence_ids(payload.claims, evidence)
    require = payload.status in (QueryStatus.ANSWERED, QueryStatus.PARTIAL)
    reason = validate_answered_claims(claims, evidence, require_claims=require)
    if not reason:  # rule gates passed → real entailment check on the live path (BL-13)
        reason, report = judge_claims(claims, evidence, llm)
        chain.metadata = {**(chain.metadata or {}), **report}
    if reason:
        return None, reason

    chain.answer = payload.answer
    chain.status = payload.status
    chain.claims = claims
    chain.missing_info = payload.missing_info
    return chain, ""


def _llm_answer(
    chain: ReasoningChain,
    evidence: list[Candidate],
    llm: LLMClient,
    *,
    conclusions: str,
    guardrail_status: str,
    repair_reason: str = "",
    tier: Tier = Tier.STRONG,
) -> AnswerPayload:
    prompt = load_prompt(PromptName.ANSWER)
    catalog = EvidencePrompt.from_candidates(evidence)
    extra = _repair_instruction(repair_reason) if repair_reason else ""
    system, user = _split(
        prompt.format(
            question=chain.question,
            evidence_list=catalog.render(content_chars=_ANSWER_EVIDENCE_CHARS),
            conclusions=conclusions or "(none)",
            guardrail_status=guardrail_status,
        )
        + extra
    )
    payload = complete_structured(
        for_role(llm, ModelRole.WRITER),
        [
            Message(role=MessageRole.SYSTEM, content=system),
            Message(role=MessageRole.USER, content=user),
        ],
        AnswerPayload,
        tier=tier,
        max_retries=1,  # P95: one repair pass max (was 2 → up to 3 LLM calls)
        role=LLMRole.COMPOSER,
    )
    for claim in payload.claims:
        claim.evidence_ids = catalog.resolve_ids(claim.evidence_ids)
    bind_source_context(payload.claims, evidence)
    return payload


def generate_answer(
    chain: ReasoningChain,
    evidence: list[Candidate],
    llm: LLMClient | None,
    *,
    conclusions: str = "",
    guardrail_status: str = "ok",
    allow_llm: bool = True,
    tier: Tier = Tier.STRONG,
    report_evidence_gaps: bool = False,
) -> ReasoningChain:
    """Generate the answer with citation intercept.

    ``report_evidence_gaps``: report missing-evidence rejections as
    ``metadata.evidence_gap`` (see :mod:`.verdict`) instead of regenerating.
    """
    _attach_evidence_catalog(chain, evidence)
    if not evidence:
        chain.honest_fallback("no evidence retrieved")
        return chain

    if not allow_llm or llm is None:
        return _offline_or_abstain(chain, evidence, conclusions)

    # Skip remote call entirely when circuit is already open (P95: avoid 3s connect).
    circuit = llm.circuit_for(tier) if isinstance(llm, CircuitControlledClient) else None
    if circuit is not None and not circuit.allow():
        record_degradation(RetrievalChannel.LLM, REASON_LLM_UNAVAILABLE, error="CircuitOpen")
        chain.metadata = {
            **(chain.metadata or {}),
            "llm_degraded": True,
            "llm_error": "CircuitOpen",
        }
        return _offline_or_abstain(chain, evidence, conclusions)

    try:
        return _generate_with_llm(
            chain,
            evidence,
            llm,
            conclusions=conclusions,
            guardrail_status=guardrail_status,
            tier=tier,
            report_evidence_gaps=report_evidence_gaps,
        )
    except Exception as exc:  # noqa: BLE001 — degrade, do not 500 the API
        return _degrade(exc, chain, evidence, conclusions=conclusions)


def _degrade(
    exc: Exception, chain: ReasoningChain, evidence: list[Candidate], *, conclusions: str
) -> ReasoningChain:
    """Upstream LLM timeouts / 5xx / circuit open: still answer extractively."""
    from agentic_graphrag.governance.budget import BudgetExceeded

    if isinstance(exc, BudgetExceeded):
        raise exc
    # The LLM channel is reported through ``metadata.llm_degraded``; the answer
    # policy turns that into a ``degraded_channels`` entry (O-9).
    record_degradation(RetrievalChannel.LLM, REASON_LLM_UNAVAILABLE, error=type(exc).__name__)
    chain.metadata = {
        **(chain.metadata or {}),
        "llm_degraded": True,
        "llm_error": type(exc).__name__,
    }
    return _offline_or_abstain(chain, evidence, conclusions)


def _generate_with_llm(
    chain: ReasoningChain,
    evidence: list[Candidate],
    llm: LLMClient,
    *,
    conclusions: str,
    guardrail_status: str,
    tier: Tier,
    report_evidence_gaps: bool = False,
) -> ReasoningChain:
    payload = _llm_answer(
        chain,
        evidence,
        llm,
        conclusions=conclusions,
        guardrail_status=guardrail_status,
        tier=tier,
    )
    applied, reason = _apply_payload(chain, payload, evidence, llm=llm)
    if applied is not None:
        return applied
    if report_evidence_gaps and report_gap(chain, reason, payload.missing_info):
        return chain  # rewording cannot fix missing evidence: back to retrieval
    return _regenerate_after_intercept(
        chain,
        evidence,
        llm,
        reason=reason or "citation gate failed",
        conclusions=conclusions,
        guardrail_status=guardrail_status,
        tier=tier,
    )


def _regenerate_after_intercept(
    chain: ReasoningChain,
    evidence: list[Candidate],
    llm: LLMClient,
    *,
    reason: str,
    conclusions: str,
    guardrail_status: str,
    tier: Tier,
) -> ReasoningChain:
    """One targeted regenerate attempt (P2-AG-05), then honest fallback."""
    chain.metadata["citation_intercept"] = True
    chain.metadata["citation_intercept_reason"] = reason
    retry = _llm_answer(
        chain,
        evidence,
        llm,
        conclusions=conclusions,
        guardrail_status=guardrail_status,
        repair_reason=reason,
        tier=tier,
    )
    applied, retry_reason = _apply_payload(chain, retry, evidence, llm=llm)
    if applied is not None:
        chain.metadata["citation_regenerated"] = True
        return applied

    chain.metadata["citation_retry_reason"] = retry_reason or reason
    chain.honest_fallback("answer claims lacked evidence citations after regenerate")
    chain.metadata["citation_fallback"] = True
    return chain
