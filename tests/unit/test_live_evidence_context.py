"""Live reasoning keeps source qualifiers and round-trips compact evidence IDs."""

import pytest

from agentic_graphrag.agent.options import CritiqueContext
from agentic_graphrag.core.evidence import Candidate, Citation
from agentic_graphrag.core.reasoning import Claim, QueryStatus, ReasoningChain
from agentic_graphrag.generation import answer, entailment


def qualified_hit(identifier="neighbor:generic-product:supplier:component-maker:0"):
    return Candidate(
        id=identifier,
        source="graph",
        content="Component Maker -[SUPPLIES_FOR]-> Test Product (Company)",
        citations=[
            Citation(
                doc_id="doc", chunk_id="chunk", span="Component Maker supplies power modules."
            ),
        ],
    )


def test_prompt_preserves_source_qualifiers_without_long_ids():
    from agentic_graphrag.core.evidence_prompt import EvidencePrompt

    hit = qualified_hit()
    catalog = EvidencePrompt.from_candidates([hit])
    rendered = catalog.render(content_chars=300)
    assert "power modules" in rendered
    assert hit.id not in rendered
    assert "[E1]" in rendered
    assert catalog.resolve_ids(["E1", "unknown"]) == [hit.id, "unknown"]
    assert hit.citations[0].span == "Component Maker supplies power modules."


def test_prompt_aliases_cannot_collide_with_real_ids():
    from agentic_graphrag.core.evidence_prompt import EvidencePrompt

    hit, short = qualified_hit(), qualified_hit("E1")
    catalog = EvidencePrompt.from_candidates([hit, short])
    assert catalog.resolve_ids(["E1"]) == ["E1"]
    assert catalog.resolve_ids(["_E1", "_E2"]) == [hit.id, short.id]


def test_prompt_limit_still_reserves_ids_from_omitted_candidates():
    from agentic_graphrag.core.evidence_prompt import EvidencePrompt

    hit = qualified_hit()
    catalog = EvidencePrompt.from_candidates([hit, qualified_hit("E1")], limit=1)
    assert catalog.resolve_ids(["E1", "_E1"]) == ["E1", hit.id]
    assert "[_E1]" in catalog.render(content_chars=300)
    assert "[_E2]" not in catalog.render(content_chars=300)


def test_source_text_is_bounded_deduplicated_and_requires_a_source():
    from agentic_graphrag.core.evidence_prompt import evidence_text

    hit = qualified_hit()
    hit.citations.extend(
        [
            hit.citations[0].model_copy(),
            Citation(span="unattributed text must not be added"),
            Citation(doc_id="doc", span="long source " * 1000),
        ]
    )
    rendered = evidence_text(hit, content_chars=100)
    assert rendered.count("power modules") == 1
    assert "unattributed" not in rendered
    assert len(rendered) <= 400


def test_critic_receives_qualifiers_and_restores_candidate_ids(monkeypatch):
    from agentic_graphrag.agent import critic

    hit = qualified_hit()

    def complete(llm, messages, model_type, **kwargs):
        assert "Source: Component Maker supplies power modules." in messages[1].content
        assert hit.id not in messages[1].content
        return critic.CriticResult(action="sufficient", evidence_ids=["E1"])

    monkeypatch.setattr(critic, "complete_structured", complete)
    ctx = CritiqueContext(
        question="Who supplies power modules?",
        sub_question="Which company supplies the modules?",
        evidence=[hit],
    )
    result = critic._llm_critique(ctx, object())
    assert result.evidence_ids == [hit.id]


def test_critic_prompt_advances_a_covered_subquestion_to_the_existing_plan(monkeypatch):
    from agentic_graphrag.agent import critic

    def complete(llm, messages, model_type, **kwargs):
        assert "Planned sub-questions remaining\n2" in messages[1].content
        assert "return sufficient with scope=sub_question" in messages[0].content
        return critic.CriticResult(action="sufficient", partial_answer="Component Maker")

    monkeypatch.setattr(critic, "complete_structured", complete)
    result = critic._llm_critique(
        CritiqueContext(
            question="Who founded the supplier?",
            sub_question="Which company supplies the modules?",
            evidence=[qualified_hit()],
            remaining_subquestions=2,
        ),
        object(),
    )
    assert result.sub_answered
    assert not result.global_answered
    assert result.scope == critic.CriticScope.SUB_QUESTION


def test_writer_restores_citations_before_validation(monkeypatch):
    hit = qualified_hit()

    def complete(llm, messages, model_type, **kwargs):
        assert "Source: Component Maker supplies power modules." in messages[1].content
        assert hit.id not in messages[1].content
        return answer.AnswerPayload(
            answer="Component Maker",
            status=QueryStatus.ANSWERED,
            claims=[Claim(text="Component Maker supplies power modules.", evidence_ids=["E1"])],
        )

    monkeypatch.setattr(answer, "complete_structured", complete)
    payload = answer._llm_answer(
        ReasoningChain(question="Who supplies power modules?"),
        [hit],
        object(),
        conclusions="",
        guardrail_status="ok",
    )
    assert payload.claims[0].evidence_ids == [hit.id]


def test_entailment_sees_the_same_source_qualifiers_as_the_writer():
    hit = qualified_hit()
    claim = Claim(text="Component Maker supplies power modules.", evidence_ids=[hit.id])
    assert "Source: Component Maker supplies power modules." in entailment._claim_block(
        0, claim, {hit.id: hit}
    )


def test_entailment_keeps_evidence_aliases_unique_across_claim_blocks():
    hits = [qualified_hit("first"), qualified_hit("second")]
    by_id = {hit.id: hit for hit in hits}
    first = Claim(text="First supported claim", evidence_ids=["first"])
    second = Claim(text="Second supported claim", evidence_ids=["second"])
    first_block = entailment._claim_block(0, first, by_id)
    second_block = entailment._claim_block(1, second, by_id)
    assert "[E1]" in first_block
    assert "[E2]" in second_block
    assert "[E1]" not in second_block


@pytest.mark.parametrize(
    "question",
    [
        "Where did Alice Vale work before becoming CEO of NewCo?",
        "Where had Alice Vale worked before joining NewCo?",
        "Before joining NewCo, where was Alice Vale employed?",
        "Which company did Alice Vale work for before becoming CEO of NewCo?",
        "Alice Vale 成为 NewCo 首席执行官之前在哪里工作？",
        "Alice Vale 在成为 NewCo 首席执行官之前曾于哪家公司任职？",
    ],
)
def test_past_employment_is_not_filtered_out_by_a_current_role(question):
    from agentic_graphrag.retrieval.graph import infer_relation_types

    assert "WORKED_AT" in (infer_relation_types(question) or [])


def test_current_employment_does_not_prefer_past_employers():
    from agentic_graphrag.retrieval.graph import infer_relation_types

    assert "WORKED_AT" not in (infer_relation_types("Who is the CEO of NewCo?") or [])


def test_past_employer_edge_is_returned_with_a_current_role_in_the_question():
    from agentic_graphrag.core.ports.stores import EntityRecord, RelationRecord
    from agentic_graphrag.retrieval.graph import GraphRetriever
    from agentic_graphrag.stores.memory_graph import InMemoryGraphStore

    graph = InMemoryGraphStore()
    graph.upsert_entities(
        [
            EntityRecord(id="alice", name="Alice Vale", type="Person"),
            EntityRecord(id="new", name="NewCo", type="Company"),
            EntityRecord(id="old", name="OldCo", type="Company"),
        ]
    )
    graph.upsert_relations(
        [
            RelationRecord(
                id="role",
                head_id="alice",
                tail_id="new",
                type="CEO_OF",
                head_name="Alice Vale",
                tail_name="NewCo",
            ),
            RelationRecord(
                id="past",
                head_id="alice",
                tail_id="old",
                type="WORKED_AT",
                head_name="Alice Vale",
                tail_name="OldCo",
            ),
        ]
    )
    hits = GraphRetriever.from_config(graph).neighbors(
        "Alice Vale",
        max_hops=1,
        sub_question="Where did Alice Vale work before becoming CEO of NewCo?",
    )
    assert any(hit.structured.get("relation") == "WORKED_AT" for hit in hits)


def test_empty_evidence_has_no_aliases():
    from agentic_graphrag.core.evidence_prompt import EvidencePrompt

    catalog = EvidencePrompt.from_candidates([])
    assert catalog.render(content_chars=100) == "(no evidence)"
    assert catalog.resolve_ids(["E1"]) == ["E1"]


def test_generated_aliases_are_restored_before_the_existing_citation_gate(monkeypatch):
    hit = qualified_hit()
    payload = answer.AnswerPayload(
        answer="Component Maker",
        status=QueryStatus.ANSWERED,
        claims=[Claim(text="Component Maker supplies power modules.", evidence_ids=["E1"])],
    )
    monkeypatch.setattr(answer, "complete_structured", lambda *args, **kwargs: payload)
    monkeypatch.setattr(answer, "judge_claims", lambda *args: ("", {}))
    chain = ReasoningChain(question="Who supplies power modules?")
    generated = answer.generate_answer(chain, [hit], object())
    assert generated.status == QueryStatus.ANSWERED
    assert generated.claims[0].evidence_ids == [hit.id]
    assert generated.metadata["evidence"][0]["id"] == hit.id
    assert not generated.metadata.get("citation_intercept")
