"""Bounded memoization must preserve relation scores."""

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

from agentic_graphrag.retrieval import graph_relation as relations


def test_repeated_relation_score_skips_cue_matching(monkeypatch):
    cue_in = Mock(wraps=relations._cue_in)
    monkeypatch.setattr(relations, "_cue_in", cue_in)
    args = ("CEO_OF", "Who leads Cache Regression Holdings?")
    expected = relations.relation_relevance(*args)
    calls = cue_in.call_count
    assert calls > 0
    assert relations.relation_relevance(*args) == expected
    assert cue_in.call_count == calls


@pytest.mark.parametrize("relation", [*relations._RELATION_CUES, "ceo_of", "UNKNOWN", ""])
@pytest.mark.parametrize(
    "question",
    [
        None,
        "",
        "   ",
        'Who is the CEO of "Example Systems"?',
        "What business connections does Acme have?",
        "这家公司的业务关系包括哪些供应和产品联系？",
        "曾在何处任职？此前的总裁是谁？",
        "Where did Alice work before?",
        "What is known about Lumen Networks?",
        "Which supplier acquired the rival and founded its parent company?",
    ],
)
def test_relation_cache_matches_unmemoized(relation, question):
    score = relations.relation_relevance
    expected = score.__wrapped__(relation, question)
    assert score(relation, question) == expected
    assert score(relation, question) == expected


def test_relation_cache_is_bounded_and_evicts():
    score = relations.relation_relevance
    score.cache_clear()
    try:
        limit = relations._RELATION_CACHE_SIZE
        for index in range(limit + 1):
            score("UNKNOWN", str(index))
        assert score.cache_info().currsize == score.cache_info().maxsize == limit
        misses = score.cache_info().misses
        assert score("UNKNOWN", "0") == 0.25
        assert score.cache_info().misses == misses + 1
    finally:
        score.cache_clear()


def test_relation_cache_supports_concurrent_queries():
    score = relations.relation_relevance
    inputs = [("CEO_OF", "Who is the CEO?"), ("WORKED_AT", "Where did Alice work before?")]
    expected = [score.__wrapped__(*args) for args in inputs] * 32
    with ThreadPoolExecutor(max_workers=8) as pool:
        actual = list(pool.map(lambda args: score(*args), inputs * 32))
    assert actual == expected
