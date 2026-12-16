"""Entity memoization preserves ordering, input scope and mutable-list ownership."""

from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from unittest.mock import Mock

import pytest

from agentic_graphrag.agent import entity_mentions as mentions

NAMES = ["Example Systems", "Sample Device", "何氏集团", "Helix Compute", "HelixCore Server"]
CASES = [
    (None, None),
    ("", []),
    (" \t\n", NAMES),
    ("Who leads Apex Holdings?", None),
    ('"sample device" and “Example Systems”', NAMES),
    ("何氏集团的母公司是谁？", NAMES),
    ("Ｗｈｏ　ｏｗｎｓ　Ｅｘａｍｐｌｅ　Ｓｙｓｔｅｍｓ？", NAMES),
    ("Who owns Example Systmes?", NAMES),
    ("Helix and Example", NAMES),
    ('"Unknown Organization" and Sample Device', []),
    ("Example Systems and Sample Device", tuple(reversed(NAMES))),
    ("Example Systems", [" Example Systems ", "Example Systems", "", "Who"]),
]


def test_repeated_extraction_skips_matching(monkeypatch):
    add_quoted = Mock(wraps=mentions._add_quoted)
    monkeypatch.setattr(mentions, "_add_quoted", add_quoted)
    text = 'Who leads "Cache Regression Holdings"?'
    expected = mentions.extract_entity_mentions(text, [])
    assert mentions.extract_entity_mentions(text, []) == expected
    assert add_quoted.call_count == 1


@pytest.mark.parametrize("text,names", CASES)
@pytest.mark.parametrize("limit", [-2, -1, 0, 1, 5, 99])
def test_entity_cache_matches_unmemoized(monkeypatch, text, names, limit):
    cached = mentions._extract_entity_mentions
    with monkeypatch.context() as context:
        context.setattr(mentions, "_extract_entity_mentions", cached.__wrapped__)
        expected = mentions.extract_entity_mentions(text, names, max_entities=limit)
    first = mentions.extract_entity_mentions(text, names, max_entities=limit)
    second = mentions.extract_entity_mentions(text, names, max_entities=limit)
    assert first == second == expected
    assert first is not second
    first.append("Caller mutation")
    assert mentions.extract_entity_mentions(text, names, max_entities=limit) == expected


def test_entity_cache_separates_limits_and_lexicons():
    text = '"Example" and "Sample Device"'
    names = ["Example Systems", "Sample Device"]
    assert mentions.extract_entity_mentions(text, names, max_entities=1) == ["Example Systems"]
    assert mentions.extract_entity_mentions(text, names, max_entities=2) == names
    names[0] = "Example Labs"
    assert mentions.extract_entity_mentions(text, names, max_entities=2) == names
    assert mentions.extract_entity_mentions(text, [], max_entities=2) == [
        "Example",
        "Sample Device",
    ]


def test_entity_cache_reuses_canonical_tuple(monkeypatch):
    names = [" Example Systems ", "Sample Device", "Example Systems", "Who"]
    canonical = mentions._sorted_lexicon(tuple(names))
    cached = Mock(wraps=mentions._extract_entity_mentions)
    monkeypatch.setattr(mentions, "_extract_entity_mentions", cached)
    mentions.extract_entity_mentions("Example Systems", names)
    mentions.extract_entity_mentions("Example Systems", tuple(names))
    assert all(call.args[1] is canonical for call in cached.call_args_list)
    assert isinstance(canonical, tuple)
    assert isinstance(mentions._extract_entity_mentions("Example Systems", canonical, 5), tuple)


def test_default_seed_lexicon_is_loaded_once(monkeypatch):
    loader = Mock(return_value=tuple(NAMES))
    default = lru_cache(maxsize=1)(mentions.default_lexicon_from_seed.__wrapped__)
    monkeypatch.setattr(mentions, "_load_seed_lexicon", loader)
    monkeypatch.setattr(mentions, "default_lexicon_from_seed", default)
    assert mentions.extract_entity_mentions("Example Systems", None) == ["Example Systems"]
    assert mentions.extract_entity_mentions("Sample Device", None) == ["Sample Device"]
    assert loader.call_count == 1


def test_entity_cache_is_bounded_and_evicts():
    cached = mentions._extract_entity_mentions
    cached.cache_clear()
    try:
        limit = mentions._ENTITY_MENTIONS_CACHE_SIZE
        for index in range(limit + 1):
            mentions.extract_entity_mentions(str(index), [])
        assert cached.cache_info().currsize == cached.cache_info().maxsize == limit
        misses = cached.cache_info().misses
        assert mentions.extract_entity_mentions("0", []) == []
        assert cached.cache_info().misses == misses + 1
    finally:
        cached.cache_clear()


def test_entity_cache_supports_concurrent_queries():
    text = '"Example" and "Sample Device"'
    lexicons = [["Example Systems", "Sample Device"], ["Example Labs", "Sample Device"]]
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(
            pool.map(lambda names: mentions.extract_entity_mentions(text, names), lexicons * 32)
        )
    assert results == lexicons * 32
    assert len({id(result) for result in results}) == len(results)
    results[0].clear()
    assert mentions.extract_entity_mentions(text, lexicons[0]) == lexicons[0]
