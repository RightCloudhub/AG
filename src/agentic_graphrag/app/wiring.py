"""Helpers for QueryService: triple loading, chain mapping, executor/LLM build."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING

from agentic_graphrag.agent.executor import Executor, ExecutorConfig, ExecutorDeps
from agentic_graphrag.app.cache_identity import configuration_identity
from agentic_graphrag.app.contracts import QueryResultData
from agentic_graphrag.app.degradation_policy import promote_degradation_fields
from agentic_graphrag.config import (
    AppConfig,
    GraphRetrievalConfig,
    RetrievalConfig,
    Settings,
    build_llm_provider,
    resolve_path,
)
from agentic_graphrag.core.enums import FusionMethod
from agentic_graphrag.core.ports.llm import LLMClient
from agentic_graphrag.core.ports.stores import GraphStore
from agentic_graphrag.core.reasoning import ReasoningChain
from agentic_graphrag.governance.budget import BudgetTracker
from agentic_graphrag.knowledge.graph_builder import load_triples_into_graph
from agentic_graphrag.knowledge.schema_check import Triple
from agentic_graphrag.llm.provider import MockLLMProvider
from agentic_graphrag.observability.degradation import ChannelHealth
from agentic_graphrag.retrieval.cache import RetrievalCache
from agentic_graphrag.retrieval.fulltext import FulltextRetriever
from agentic_graphrag.retrieval.graph import GraphRetriever
from agentic_graphrag.retrieval.rerankers import build_reranker
from agentic_graphrag.retrieval.vector import VectorRetriever
from agentic_graphrag.stores.factory import StoreBundle

if TYPE_CHECKING:
    pass

ANSWER_CACHE_TTL_SECONDS = 3600.0
DEFAULT_FUSION_METHOD = FusionMethod.RRF
MIN_COST_UNITS = 0.01
COST_UNITS_PER_LLM_CALL = 0.01


def _load_triples(path: Path) -> list[Triple]:
    if not path.exists():
        return []
    return [
        Triple.model_validate(json.loads(line))
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _entities_from_triples(triples: list[Triple]) -> list[str]:
    names = {t.head.name.strip() for t in triples if t.head.name.strip()} | {
        t.tail.name.strip() for t in triples if t.tail.name.strip()
    }
    return sorted(names, key=lambda s: (-len(s), s.lower()))


def _chain_to_data(chain: ReasoningChain) -> QueryResultData:
    # Degradation state lives in chain metadata; promote it (same helper the
    # answer-cache replay path uses) so both report the same channels.
    payload = promote_degradation_fields(chain.model_dump(mode="json"))
    meta = payload.get("metadata") or {}
    # Evidence catalog promoted for UI citation click-through.
    if isinstance(meta, dict) and not payload.get("evidence"):
        payload["evidence"] = meta.get("evidence") or []
    return QueryResultData.model_validate(payload)


def build_executor_for_service(
    *,
    bundle: StoreBundle,
    cfg: AppConfig,
    settings: Settings,
    allow_llm: bool,
    known_entities: list[str],
    retrieval_cache: RetrievalCache | None,
    enable_cache: bool,
    tenant_id: str | None = None,
    budget: BudgetTracker | None = None,
) -> Executor:
    ret = cfg.retrieval
    # One health object per query run, shared by every retriever and the executor
    # so each swallowed failure lands in the same `degraded_channels` list (O-9).
    health = ChannelHealth()
    reranker = build_reranker(ret.rerank, health=health, budget=budget) if allow_llm else None
    vec_k, ft_k = _recall_sizes(ret, reranked=reranker is not None)
    graph_ret = GraphRetriever.from_config(
        bundle.graph,
        _graph_config(ret, reranked=reranker is not None),
        health=health,
        visibility=bundle.visibility,
    )
    fulltext_ret = FulltextRetriever(bundle.fulltext, top_k=ft_k, health=health)
    llm_for_embed = _embed_llm(allow_llm=allow_llm, settings=settings, cfg=cfg, budget=budget)
    vector_ret = VectorRetriever(bundle.vector, llm_for_embed, top_k=vec_k, health=health)
    deps = ExecutorDeps(
        vector=vector_ret,
        fulltext=fulltext_ret,
        llm=llm_for_embed if allow_llm else None,
        known_entities=known_entities,
        tenant_id=tenant_id,
        health=health,
        visibility=bundle.visibility,
    )
    config = ExecutorConfig(
        parallel=bool(ret.parallel),
        fusion_method=(ret.fusion_method or DEFAULT_FUSION_METHOD),
        fusion_k=int(ret.fusion_k),
        cache=retrieval_cache if enable_cache and reranker is None else None,
        reranker=reranker,
        candidate_pool=ret.rerank.candidate_pool if reranker is not None else None,
        cache_policy=configuration_identity(cfg, allow_llm=allow_llm),
    )
    if reranker is not None:
        config.fusion_limit = ret.rerank.top_n or ret.top_k
    if retrieval_cache is not None:
        retrieval_cache.tenant_generation = bundle.visibility.generation
    return Executor(graph=graph_ret, deps=deps, config=config)


def _graph_config(ret: RetrievalConfig, *, reranked: bool) -> GraphRetrievalConfig:
    graph = ret.graph.model_copy(deep=True)
    if reranked:
        pool = ret.rerank.candidate_pool
        graph.max_neighbors_per_layer = max(pool, graph.max_neighbors_per_layer)
        graph.max_paths = max(pool, graph.max_paths)
        graph.beam_width = max(pool, graph.beam_width)
    return graph


def _recall_sizes(ret: RetrievalConfig, *, reranked: bool) -> tuple[int, int]:
    """Stage-1 recall per channel: widened to the candidate pool when re-ranking."""
    if not reranked:
        return int(ret.vector_top_k), int(ret.fulltext_top_k)
    pool = int(ret.rerank.candidate_pool)
    return pool, pool


def build_llm_for_service(
    *,
    allow_llm: bool,
    settings: Settings,
    cfg: AppConfig,
    budget: BudgetTracker,
) -> LLMClient | MockLLMProvider:
    if allow_llm and settings.llm_api_key:
        return build_llm_provider(
            budget=budget,
            cache_dir=resolve_path(cfg.paths.cache_dir) / "llm",
            settings=settings,
            cfg=cfg,
        )
    return MockLLMProvider(budget=budget)


def _embed_llm(
    *,
    allow_llm: bool,
    settings: Settings,
    cfg: AppConfig,
    budget: BudgetTracker | None = None,
) -> LLMClient | MockLLMProvider:
    if allow_llm and settings.llm_api_key:
        return build_llm_provider(settings=settings, cfg=cfg, budget=budget)
    return MockLLMProvider(budget=budget)


def cost_units_for_chain(llm_calls: int) -> float:
    return max(MIN_COST_UNITS, llm_calls * COST_UNITS_PER_LLM_CALL)


def _load_seed_graph(graph: GraphStore, triples: list[Triple]) -> None:
    """Load seed triples through the ingestion gate, logging any rejections."""
    stats = load_triples_into_graph(graph, triples, clear_first=True)
    rejected = int(stats.get("triples_rejected", 0))
    if rejected:
        logging.getLogger(__name__).warning(
            "seed graph: %s/%s triples rejected by the ingestion gate (%s)",
            rejected,
            stats.get("triples_input", len(triples)),
            stats.get("rejection_reasons", {}),
        )
