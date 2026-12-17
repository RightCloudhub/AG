"""Direct tier: chit-chat and refused input need no retrieval or model call."""

from __future__ import annotations

from agentic_graphrag.agent.chitchat import try_chitchat_answer
from agentic_graphrag.agent.input_policy import refusal_chain, screen_question
from agentic_graphrag.agent.loop_stream_events import EVENT_FINAL_CHAIN, EVENT_TRIAGE
from agentic_graphrag.agent.pipeline_tiers import ENGINE_DIRECT, ROUTE_DIRECT, stamp_execution
from agentic_graphrag.core.reasoning import ReasoningChain


def _direct(chain: ReasoningChain) -> ReasoningChain:
    return stamp_execution(
        chain,
        initial_route=ROUTE_DIRECT,
        final_route=ROUTE_DIRECT,
        engine=ENGINE_DIRECT,
        escalation_reason="",
    )


def direct_route(
    question: str, *, allow_llm: bool = False
) -> tuple[list[tuple[str, object]] | None, str]:
    """Return (events, screened question); events are None when retrieval is needed."""
    chitchat = try_chitchat_answer(question)
    if chitchat is not None:
        meta: dict[str, object] = {
            "route": "chitchat",
            "rationale": "greeting_or_capability",
            "estimated_hops": 0,
            "confidence": 1.0,
            "rule_hit": "chitchat",
            **({"question_kind": "chitchat", "budget_tier": "small"} if allow_llm else {}),
        }
        return [(EVENT_TRIAGE, meta), (EVENT_FINAL_CHAIN, _direct(chitchat))], question
    screened = screen_question(question)
    if not screened.refused:
        return None, screened.question
    meta = {
        "route": "agentic",
        "rationale": screened.reason,
        "estimated_hops": 0,
        "confidence": 1.0,
        "rule_hit": "input_policy",
    }
    refusal = _direct(refusal_chain(question, screened.reason))
    return [(EVENT_TRIAGE, meta), (EVENT_FINAL_CHAIN, refusal)], question
