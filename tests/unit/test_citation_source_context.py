"""Cited source fragments keep their retrieved entity context at the citation gate."""

from agentic_graphrag.core.evidence import Candidate, Citation
from agentic_graphrag.core.reasoning import Claim, QueryStatus, ReasoningChain
from agentic_graphrag.generation import answer


def graph_hit(identifier, head, relation, tail, *, span=None, attributed=True):
    return Candidate(
        id=identifier,
        source="graph",
        content=f"{head} -[{relation}]-> {tail}",
        structured={"kind": "neighbor", "head": head, "relation": relation, "tail": tail},
        citations=[Citation(doc_id="doc" if attributed else None, span=span)] if span else [],
    )


def generate_payload(
    monkeypatch, evidence, *, identifiers=None, text="Vendor supplies Manufacturer."
):
    payload = answer.AnswerPayload(
        answer=text,
        status=QueryStatus.ANSWERED,
        claims=[
            Claim(
                text=text,
                evidence_ids=identifiers if identifiers is not None else ["E1"],
            )
        ],
    )
    monkeypatch.setattr(answer, "complete_structured", lambda *args, **kwargs: payload)
    return answer._llm_answer(
        ReasoningChain(question="Who supplies Manufacturer?"),
        evidence,
        object(),
        conclusions="",
        guardrail_status="ok",
    )


def test_writer_binds_the_retrieved_producer_for_a_product_source_fragment(monkeypatch):
    supplier = graph_hit(
        "supplier", "Vendor", "SUPPLIES", "Manufacturer", span="chips for Test Product"
    )
    producer = graph_hit("producer", "Manufacturer", "PRODUCES", "Test Product")
    unrelated = graph_hit("unrelated", "Another Company", "PRODUCES", "Test Product")
    evidence = [supplier, producer, unrelated]
    before = [hit.model_copy(deep=True) for hit in evidence]
    payload = generate_payload(monkeypatch, evidence)
    assert payload.claims[0].evidence_ids == [supplier.id, producer.id]
    assert evidence == before


def test_unknown_and_empty_citations_do_not_gain_context(monkeypatch):
    supplier = graph_hit(
        "supplier", "Vendor", "SUPPLIES", "Manufacturer", span="chips for Test Product"
    )
    producer = graph_hit("producer", "Manufacturer", "PRODUCES", "Test Product")
    for identifiers in ([], ["unknown"]):
        payload = generate_payload(monkeypatch, [supplier, producer], identifiers=identifiers)
        assert payload.claims[0].evidence_ids == identifiers


def test_unattributed_source_does_not_add_context(monkeypatch):
    supplier = graph_hit(
        "supplier",
        "Vendor",
        "SUPPLIES",
        "Manufacturer",
        span="chips for Test Product",
        attributed=False,
    )
    producer = graph_hit("producer", "Manufacturer", "PRODUCES", "Test Product")
    payload = generate_payload(monkeypatch, [supplier, producer])
    assert payload.claims[0].evidence_ids == [supplier.id]


def test_source_context_requires_the_exact_entity_name(monkeypatch):
    supplier = graph_hit(
        "supplier", "Vendor", "SUPPLIES", "Manufacturer", span="chips for Test ProductPlus"
    )
    producer = graph_hit("producer", "Manufacturer", "PRODUCES", "Test Product")
    payload = generate_payload(monkeypatch, [supplier, producer])
    assert payload.claims[0].evidence_ids == [supplier.id]


def test_source_context_cannot_invent_a_missing_relation(monkeypatch):
    supplier = graph_hit(
        "supplier", "Vendor", "SUPPLIES", "Manufacturer", span="chips for Test Product"
    )
    payload = generate_payload(monkeypatch, [supplier])
    assert payload.claims[0].evidence_ids == [supplier.id]


def test_prompt_labels_are_not_treated_as_source_entity_mentions(monkeypatch):
    supplier = graph_hit("supplier", "Vendor", "SUPPLIES", "Manufacturer", span="advanced chips")
    unrelated = graph_hit("unrelated", "Manufacturer", "PARTNER_OF", "Source")
    payload = generate_payload(monkeypatch, [supplier, unrelated])
    assert payload.claims[0].evidence_ids == [supplier.id]


def test_context_requires_a_complete_structured_graph_relation(monkeypatch):
    supplier = graph_hit(
        "supplier", "Vendor", "SUPPLIES", "Manufacturer", span="chips for Test Product"
    )
    malformed = graph_hit("malformed", "Manufacturer", "PRODUCES", "Test Product")
    malformed.structured.pop("relation")
    payload = generate_payload(monkeypatch, [supplier, malformed])
    assert payload.claims[0].evidence_ids == [supplier.id]


def test_context_does_not_add_links_between_entities_already_cited(monkeypatch):
    first = graph_hit(
        "first",
        "Vendor",
        "SUPPLIES",
        "Manufacturer",
        span="Vendor supplies Manufacturer and Other Manufacturer",
    )
    second = graph_hit("second", "Vendor", "SUPPLIES", "Other Manufacturer")
    competition = graph_hit("competition", "Manufacturer", "COMPETES_WITH", "Other Manufacturer")
    payload = generate_payload(monkeypatch, [first, second, competition], identifiers=["E1", "E2"])
    assert payload.claims[0].evidence_ids == [first.id, second.id]


def test_source_context_is_bounded_and_existing_citations_are_not_duplicated(monkeypatch):
    supplier = graph_hit(
        "supplier",
        "Vendor",
        "SUPPLIES",
        "Manufacturer",
        span="chips for First Product, Second Product and Third Product",
    )
    producers = [
        graph_hit(f"producer-{index}", "Manufacturer", "PRODUCES", name)
        for index, name in enumerate(("First Product", "Second Product", "Third Product"))
    ]
    payload = generate_payload(monkeypatch, [supplier, *producers], identifiers=["E1", "E2"])
    assert payload.claims[0].evidence_ids == [supplier.id, *(hit.id for hit in producers)]
    payload = generate_payload(monkeypatch, [supplier, *producers])
    assert payload.claims[0].evidence_ids == [supplier.id, producers[0].id, producers[1].id]


def test_added_context_reaches_entailment_without_a_regeneration(monkeypatch):
    supplier = graph_hit(
        "supplier", "Vendor", "SUPPLIES", "Manufacturer", span="chips for Test Product"
    )
    producer = graph_hit("producer", "Manufacturer", "PRODUCES", "Test Product")
    payload = generate_payload(monkeypatch, [supplier, producer])
    calls = []

    def judge(claims, evidence, llm):
        calls.append(claims[0].evidence_ids)
        assert claims[0].evidence_ids == [supplier.id, producer.id]
        return "", {}

    monkeypatch.setattr(answer, "judge_claims", judge)
    chain = answer.generate_answer(
        ReasoningChain(question="Who supplies Manufacturer?"), [supplier, producer], object()
    )
    assert chain.status == QueryStatus.ANSWERED
    assert chain.claims[0].evidence_ids == payload.claims[0].evidence_ids
    assert len(calls) == 1
    assert not chain.metadata.get("citation_regenerated")


def test_added_context_does_not_bypass_a_rejected_claim(monkeypatch):
    from agentic_graphrag.generation.entailment import NOT_ENTAILED

    supplier = graph_hit(
        "supplier", "Vendor", "SUPPLIES", "Manufacturer", span="chips for Test Product"
    )
    producer = graph_hit("producer", "Manufacturer", "PRODUCES", "Test Product")
    generate_payload(monkeypatch, [supplier, producer], text="Vendor produces Test Product.")
    monkeypatch.setattr(answer, "judge_claims", lambda *args: (NOT_ENTAILED, {}))
    chain = answer.generate_answer(
        ReasoningChain(question="Who produces Test Product?"), [supplier, producer], object()
    )
    assert chain.status == QueryStatus.NO_ANSWER
    assert chain.metadata.get("citation_fallback")
    assert not chain.claims
