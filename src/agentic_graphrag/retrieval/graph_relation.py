"""Relation scoring helpers for graph beam retrieval."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from functools import lru_cache

from agentic_graphrag.core.ports.stores import EntityRecord, RelationRecord
from agentic_graphrag.knowledge.temporal import temporal_weight

RelationEmbedSim = Callable[[str, str | None], float | None]

# Lexical relation cues; optional embed blend via blend_relation_score.
_RELATION_CUES: dict[str, tuple[str, ...]] = {
    # Include Chinese surface forms so bilingual questions score the same edges.
    "CEO_OF": (
        "ceo",
        "chief executive",
        "leads",
        "leader",
        "headed by",
        "首席执行官",
        "总裁",
    ),
    "WORKS_AT": ("work", "works", "worked", "employ", "job", "role", "title", "任职", "就职"),
    "WORKED_AT": (
        "previously work",
        "worked at",
        "former",
        "prior",
        "previously",
        "曾在",
        "此前",
    ),
    # Ownership edges also answer "acquired / 收购" questions in this corpus.
    "PARENT_OF": (
        "parent",
        "owns",
        "own",
        "holding",
        "subsidiary of",
        "parent company",
        "acquir",
        "bought",
        "收购",
        "母公司",
        "控股",
        "旗下",
    ),
    "SUBSIDIARY_OF": (
        "subsidiary",
        "owned by",
        "child company",
        "unit of",
        "子公司",
        "被收购",
    ),
    "PRODUCES": ("produce", "product", "manufactur", "makes", "offers", "生产", "产品"),
    "COMPETES_WITH": ("compet", "rival", "versus", "vs", "竞争", "竞品"),
    "SUPPLIES": ("suppl", "vendor", "logistics", "供应", "物流"),
    "SUPPLIES_FOR": ("suppl", "component", "parts for", "供应"),
    "PARTICIPATED_IN": ("participat", "event", "partnership", "deal", "summit", "参与", "合作"),
    "ACQUIRED": ("acquir", "bought", "merger", "m&a", "收购"),
    "FOUNDED": ("found", "founder", "co-found", "创立", "创始人", "创办"),
    "PARTNER_OF": ("partner", "alliance", "collaborat", "合作伙伴"),
    "LOCATED_IN": (
        "located",
        "based in",
        "headquarter",
        "hq",
        "city",
        "总部",
        "位于",
        "坐落",
    ),
}

_HISTORICAL_EMPLOYMENT = re.compile(
    r"\b(?:work(?:ed|s)?|employ(?:ed|er|ment)?)\b.*\bbefore\b"
    r"|\bbefore\b.*\b(?:work(?:ed|s)?|employ(?:ed|er|ment)?)\b"
    r"|(?:之前|以前).*(?:工作|任职|就职)|(?:工作|任职|就职).*(?:之前|以前)"
)
_BROAD_CONNECTION_QUERY = re.compile(
    r"\b(?:business (?:connections?|relationships?)|"
    r"(?:shared|common) (?:business )?connections?|all relationships?)\b"
    r"|业务关系|商业关系|共同联系|共同关联"
)
_BUSINESS_CONNECTION_RELS = frozenset(
    {
        "PARENT_OF",
        "SUBSIDIARY_OF",
        "COMPETES_WITH",
        "SUPPLIES",
        "SUPPLIES_FOR",
        "PARTICIPATED_IN",
        "ACQUIRED",
        "PARTNER_OF",
    }
)

_EMBED_RERANK_WEIGHT = 0.35
_RELATION_CACHE_SIZE = 8192  # Covers the ~5,740 distinct relation/question pairs in G2.


def blend_relation_score(
    lexical: float,
    embed_sim: float | None,
    *,
    embed_weight: float = _EMBED_RERANK_WEIGHT,
) -> float:
    """Blend lexical cue with optional embed sim in [0,1]; None embed keeps lexical."""
    lex = max(0.0, min(1.0, lexical))
    if embed_sim is None:
        return lex
    w = max(0.0, min(1.0, embed_weight))
    emb = max(0.0, min(1.0, float(embed_sim)))
    return (1.0 - w) * lex + w * emb


@lru_cache(maxsize=_RELATION_CACHE_SIZE)
def relation_relevance(relation_type: str, sub_question: str | None) -> float:
    """Score in [0, 1] how well a relation type matches the sub-question text."""
    if not sub_question:
        return 0.5
    q = sub_question.lower()
    if _BROAD_CONNECTION_QUERY.search(q):
        # Put organization connections ahead of role/location context within the prompt cap.
        return 0.5 if relation_type.upper() in _BUSINESS_CONNECTION_RELS else 0.25
    cues = _RELATION_CUES.get(relation_type.upper(), ())
    if not cues:
        # Unknown relation: mild default so it is not totally pruned
        return 0.25
    hits = sum(1 for c in cues if _cue_in(c, q))
    if relation_type.upper() == "WORKED_AT" and _HISTORICAL_EMPLOYMENT.search(q):
        hits += 1
    if hits == 0:
        return 0.08
    return min(1.0, 0.45 + 0.2 * hits)


@lru_cache(maxsize=512)
def _cue_pattern(cue: str) -> re.Pattern[str]:
    # Left word boundary only: cues are stems ("compet", "suppl"), but must not
    # fire inside other words ("work" in "Lumen Networks", "own" in "known").
    return re.compile(rf"(?<![a-z0-9]){re.escape(cue)}")


def _cue_in(cue: str, text: str) -> bool:
    return bool(_cue_pattern(cue).search(text))


def infer_relation_types(
    sub_question: str | None,
    *,
    available: Iterable[str] | None = None,
    min_score: float = 0.2,
) -> list[str] | None:
    """Return preferred relation types for the sub-question, or None if unfiltered.

    None means "no strong cue" → caller may still score edges but not hard-filter.
    """
    if not sub_question or not sub_question.strip():
        return None
    if _BROAD_CONNECTION_QUERY.search(sub_question.lower()):
        return None
    avail = {a.upper() for a in available} if available is not None else None
    scored = _score_relation_cues(sub_question, avail, min_score)
    if not scored:
        return None
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [r for _, r in scored]


def _score_relation_cues(
    sub_question: str,
    avail: set[str] | None,
    min_score: float,
) -> list[tuple[float, str]]:
    scored: list[tuple[float, str]] = []
    for rel in _RELATION_CUES:
        if avail is not None and rel not in avail:
            continue
        s = relation_relevance(rel, sub_question)
        if s >= min_score:
            scored.append((s, rel))
    return scored


def edge_score(
    rel: RelationRecord,
    sub_question: str | None,
    *,
    embed_sim: float | None = None,
) -> float:
    conf = float(rel.confidence) if rel.confidence is not None else 1.0
    conf = max(0.0, min(1.0, conf))
    rel_score = blend_relation_score(relation_relevance(rel.type, sub_question), embed_sim)
    # BL-14: a closed (historical) fact ranks below the current one unless the
    # question asks about the past.
    return conf * rel_score * temporal_weight(rel.attributes, sub_question)


def path_signature(nodes: list[EntityRecord], rels: list[RelationRecord]) -> str:
    parts: list[str] = []
    for i, n in enumerate(nodes):
        parts.append(n.name.lower())
        if i < len(rels):
            parts.append(rels[i].type.upper())
    return "|".join(parts)


def normalize_name(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip().lower())
