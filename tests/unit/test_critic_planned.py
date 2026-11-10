"""Only attributed, unambiguous intermediate graph facts skip model critique."""

from __future__ import annotations

import json

import pytest

from agentic_graphrag.agent.critic import CriticAction, CriticScope, critique
from agentic_graphrag.agent.guardrails import GuardrailConfig
from agentic_graphrag.agent.options import CritiqueContext
from agentic_graphrag.config import AppConfig
from agentic_graphrag.core.evidence import Candidate, Citation


class CountingLLM:
    def __init__(self):
        self.calls = 0

    def complete(self, messages, **kwargs):
        self.calls += 1
        return json.dumps({"action": "next_hop", "rationale": "model review required"})


def edge(head="Mara Chen", relation="CEO_OF", tail="Orion Systems", *, source=True, id="edge"):
    return Candidate(
        id=id,
        source="graph_neighbor",
        content=f"{head} -[{relation}]-> {tail}",
        structured={"head": head, "relation": relation, "tail": tail},
        citations=[Citation(doc_id="source", span=f"{head} {relation} {tail}")] if source else [],
    )


def context(evidence, **kwargs):
    return CritiqueContext(
        question="Who is the CEO of Orion Systems' parent company?",
        sub_question=kwargs.pop("sub_question", "Who is the CEO of Orion Systems?"),
        evidence=evidence,
        remaining_subquestions=kwargs.pop("remaining_subquestions", 1),
        max_hops=4,
        critic_mode=kwargs.pop("critic_mode", "planned"),
        **kwargs,
    )


def test_default_planned_mode_is_wired_into_query_guardrails():
    cfg = AppConfig()
    assert cfg.guardrails.critic_mode == "planned"
    assert GuardrailConfig.from_app_config(cfg).critic_mode == "planned"
    assert CritiqueContext(question="q", sub_question="q", evidence=[]).critic_mode == "planned"


@pytest.mark.parametrize(
    ("question", "fact", "answer"),
    [
        ("Who is the CEO of Orion Systems?", edge(), "Mara Chen"),
        (
            "What is the parent company of Orion Systems?",
            edge("Nebula Group", "PARENT_OF"),
            "Nebula Group",
        ),
        (
            "What is the parent company of Orion Systems?",
            edge("Orion Systems", "SUBSIDIARY_OF", "Nebula Group"),
            "Nebula Group",
        ),
        (
            "Which company produces Photon Processor?",
            edge("Orion Systems", "PRODUCES", "Photon Processor"),
            "Orion Systems",
        ),
    ],
)
def test_unique_attributed_intermediate_relation_advances_without_model(question, fact, answer):
    llm = CountingLLM()
    result = critique(context([fact], sub_question=question), llm)
    assert llm.calls == 0
    assert result.action is CriticAction.SUFFICIENT
    assert result.scope is CriticScope.SUB_QUESTION
    assert result.sub_answered and not result.global_answered
    assert result.partial_answer == answer
    assert result.evidence_ids == [fact.id]
    assert "critic_tier=graph" in result.rationale


@pytest.mark.parametrize(
    ("facts", "kwargs"),
    [
        ([edge(source=False)], {}),
        ([edge(), edge("Tomas Reed", id="conflict")], {}),
        ([edge("Orion Systems", "CEO_OF", "Mara Chen")], {}),
        ([edge(relation="FOUNDED")], {}),
        ([edge()], {"remaining_subquestions": 0}),
        ([edge()], {"hop": 4}),
        ([edge()], {"sub_question": "Who was the CEO of Orion Systems?"}),
        ([edge()], {"sub_question": "Who is the CEO of Orion Systems before 2020?"}),
        ([edge()], {"sub_question": "Who is the CEO and founder of Orion Systems?"}),
        ([edge()], {"sub_question": "Is Mara Chen the CEO of Orion Systems?"}),
        ([edge()], {"sub_question": "Who is the CEO of Orion Systems and Nebula Group?"}),
        ([edge("Vendor", "SUPPLIES")], {"sub_question": "Which companies supply Orion Systems?"}),
        ([edge()], {"critic_mode": "llm"}),
        ([Candidate(id="text", source="fulltext", content="Mara Chen is CEO.")], {}),
    ],
)
def test_ambiguous_unattributed_global_or_free_form_question_still_uses_model(facts, kwargs):
    llm = CountingLLM()
    result = critique(context(facts, **kwargs), llm)
    assert llm.calls == 1
    assert result.action is CriticAction.NEXT_HOP


def test_conflicting_unattributed_edge_also_requires_model():
    llm = CountingLLM()
    critique(context([edge(), edge("Tomas Reed", source=False, id="conflict")]), llm)
    assert llm.calls == 1


def test_unrelated_neighbors_do_not_pollute_dependency_answer():
    llm = CountingLLM()
    result = critique(
        context([edge(), edge("Tomas Reed", tail="Nebula Group", id="unrelated")]), llm
    )
    assert llm.calls == 0
    assert result.partial_answer == "Mara Chen"
    assert result.evidence_ids == ["edge"]
