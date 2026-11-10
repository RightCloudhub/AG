"""Completed live hops retain the original plan and its dependency bindings."""

import pytest

from agentic_graphrag.agent import critic
from agentic_graphrag.agent.guardrails import GuardrailConfig, Guardrails
from agentic_graphrag.agent.loop_handlers import (
    CriticApplyCtx,
    advance_past_skipped,
    apply_critic_result,
)
from agentic_graphrag.agent.memory import MemoryState
from agentic_graphrag.agent.options import CritiqueContext
from agentic_graphrag.agent.plan_dag import SubQuestion
from agentic_graphrag.core.evidence import Candidate
from agentic_graphrag.core.reasoning import ReasoningChain, ReasoningStep


def model_result(monkeypatch, *, remaining=2, **decision):
    payload = critic.CriticResult(
        partial_answer="Producer Co",
        evidence_ids=["E1"],
        **decision,
    )
    monkeypatch.setattr(critic, "complete_structured", lambda *args, **kwargs: payload)
    context = CritiqueContext(
        question="Who is the CEO of the parent company of the producer of Test Product?",
        sub_question="Which company produces Test Product?",
        remaining_subquestions=remaining,
        evidence=[
            Candidate(
                id="producer-edge",
                source="graph",
                content="Producer Co -[PRODUCES]-> Test Product (Product)",
            )
        ],
    )
    return critic._llm_critique(context, object())


@pytest.mark.parametrize("follow_up", [None, "What is the parent company of Producer Co?"])
@pytest.mark.parametrize("at_hop_limit", [False, True])
def test_completed_hop_advances_the_original_dependency(monkeypatch, follow_up, at_hop_limit):
    result = model_result(
        monkeypatch,
        action="next_hop",
        sub_answered=True,
        new_sub_question=follow_up,
    )
    plan = [
        SubQuestion(id="sq1", text="Which company produces Test Product?"),
        SubQuestion(
            id="sq2",
            text="What is the parent company of {from:sq1}?",
            depends_on=["sq1"],
            is_placeholder=True,
        ),
        SubQuestion(
            id="sq3",
            text="Who is the CEO of {from:sq2}?",
            depends_on=["sq2"],
            is_placeholder=True,
        ),
    ]
    guard_cfg = GuardrailConfig(max_hops=1 if at_hop_limit else 4)
    guards = Guardrails(guard_cfg)
    guards.on_hop_start()
    memory = MemoryState()
    memory.mark_subquestion(plan[0].text)
    state = {
        "question": "Who is the CEO of the parent company of the producer of Test Product?",
        "chain": ReasoningChain(
            question="Who is the CEO?",
            steps=[ReasoningStep(hop=1, sub_question=plan[0].text)],
        ),
        "sub_questions": plan,
        "current_index": 0,
        "hop": 1,
        "evidence": {},
        "done": False,
        "allow_llm": True,
    }
    updated = apply_critic_result(
        CriticApplyCtx(
            state=state,
            result=result,
            sq=plan[0],
            sq_text=plan[0].text,
            sq_id=plan[0].id,
            idx=0,
            remaining=2,
            memory=memory,
            guards=guards,
            guard_cfg=guard_cfg,
        )
    )
    assert updated["current_index"] == 1
    assert updated["sub_questions"] == plan
    assert updated["done"] is at_hop_limit
    advanced, current = advance_past_skipped(updated, memory)
    assert current is not None and current.id == "sq2"
    assert current.text == "What is the parent company of Producer Co?"
    assert not advanced["chain"].metadata.get("skipped_sub_questions")
    assert result.action == critic.CriticAction.SUFFICIENT
    assert result.new_sub_question is None
    assert result.evidence_ids == ["producer-edge"]
    assert not result.global_answered


@pytest.mark.parametrize(
    ("action", "sub_answered", "remaining"),
    [("next_hop", False, 2), ("next_hop", True, 0), ("rewrite", True, 2), ("give_up", True, 2)],
)
def test_incomplete_terminal_and_rewrite_decisions_keep_their_action(
    monkeypatch, action, sub_answered, remaining
):
    follow_up = "Retrieve the missing fact."
    result = model_result(
        monkeypatch,
        remaining=remaining,
        action=action,
        sub_answered=sub_answered,
        new_sub_question=follow_up,
    )
    assert result.action == action
    assert result.new_sub_question == follow_up


def test_offline_critic_does_not_call_live_normalization(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Offline reasoning must not enter live response normalization")

    monkeypatch.setattr(critic, "_normalize_scope", unexpected)
    result = critic.critique(
        CritiqueContext(
            question="Which company produces Test Product?",
            sub_question="Which company produces Test Product?",
            evidence=[
                Candidate(
                    id="edge",
                    source="graph",
                    content="Producer Co -[PRODUCES]-> Test Product (Product)",
                )
            ],
        ),
        allow_llm=False,
    )
    assert result.action == critic.CriticAction.SUFFICIENT
