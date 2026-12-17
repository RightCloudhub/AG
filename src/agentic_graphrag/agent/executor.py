"""Executor: choose tools and run retrieval (FR-AG-03 / P3-PERF-02/03)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from agentic_graphrag.agent.entities import extract_entity_mentions, is_stopword_entity
from agentic_graphrag.agent.entity_linking import link_ambiguous_mention
from agentic_graphrag.agent.executor_dispatch import (
    cache_hit_result,
    dispatch,
    fuse_and_cache,
    run_tool_specs,
)
from agentic_graphrag.agent.executor_plan import (
    build_heuristic,
    choose_tools,
    split_prompt,
)
from agentic_graphrag.core.constants import DEFAULT_RRF_K
from agentic_graphrag.core.enums import ExternalToolName, FusionMethod, RetrievalTool
from agentic_graphrag.core.evidence import Candidate
from agentic_graphrag.core.ports.llm import LLMClient
from agentic_graphrag.core.ports.visibility import (
    AllVisible,
    ChunkVisibility,
    filter_visible_candidates,
)
from agentic_graphrag.core.reasoning import ToolCallTrace
from agentic_graphrag.observability.degradation import ChannelHealth
from agentic_graphrag.retrieval.cache import RetrievalCache
from agentic_graphrag.retrieval.fulltext import FulltextRetriever
from agentic_graphrag.retrieval.fusion import Reranker
from agentic_graphrag.retrieval.graph import GraphRetriever
from agentic_graphrag.retrieval.vector import VectorRetriever

if TYPE_CHECKING:
    from agentic_graphrag.agent.tools import ToolRegistry

DEFAULT_FUSION_METHOD = FusionMethod.RRF
DEFAULT_FUSION_K = DEFAULT_RRF_K
DEFAULT_FUSION_LIMIT = 30

__all__ = [
    "Executor",
    "ExecutorConfig",
    "ExecutorDeps",
    "ExecutorPlan",
    "ToolCallSpec",
    "_extract_quoted_or_capitals",
    "_split",
]


class ToolCallSpec(BaseModel):
    tool: RetrievalTool | ExternalToolName
    args: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""


class ExecutorPlan(BaseModel):
    tool_calls: list[ToolCallSpec] = Field(default_factory=list)


@dataclass
class ExecutorDeps:
    """Optional retrieval/LLM dependencies for Executor."""

    vector: VectorRetriever | None = None
    fulltext: FulltextRetriever | None = None
    llm: LLMClient | None = None
    known_entities: list[str] | None = None
    tenant_id: str | None = None
    # Per-run channel health (O-9): the retrievers and the executor share one
    # instance so a swallowed tool failure is visible in the response.
    health: ChannelHealth | None = None
    visibility: ChunkVisibility | None = None


@dataclass
class ExecutorConfig:
    """Runtime options for parallel retrieval and fusion."""

    llm_only: bool = False
    parallel: bool = True
    fusion_method: FusionMethod = DEFAULT_FUSION_METHOD
    fusion_k: int = DEFAULT_FUSION_K
    fusion_limit: int | None = DEFAULT_FUSION_LIMIT
    cache: RetrievalCache | None = None
    reranker: Reranker | None = None
    candidate_pool: int | None = None
    cache_policy: str = ""


class Executor:
    """Choose tools and retrieve evidence for a sub-question.

    Preferred construction::

        Executor(graph, deps=ExecutorDeps(...), config=ExecutorConfig(...))

    Flat keyword args remain supported for call-site compatibility.
    """

    def __init__(
        self,
        graph: GraphRetriever,
        deps: ExecutorDeps | None = None,
        config: ExecutorConfig | None = None,
        *,
        vector: VectorRetriever | None = None,
        fulltext: FulltextRetriever | None = None,
        llm: LLMClient | None = None,
        known_entities: list[str] | None = None,
        parallel: bool | None = None,
        fusion_method: FusionMethod | None = None,
        fusion_k: int | None = None,
        fusion_limit: int | None = None,
        cache: RetrievalCache | None = None,
        reranker: Reranker | None = None,
        tools: ToolRegistry[list[Candidate]] | None = None,
        health: ChannelHealth | None = None,
    ) -> None:
        self.graph = graph
        self.deps = deps or ExecutorDeps(
            vector=vector,
            fulltext=fulltext,
            llm=llm,
            known_entities=known_entities,
            health=health,
        )
        self.config = _merge_config(
            config,
            parallel=parallel,
            fusion_method=fusion_method,
            fusion_k=fusion_k,
            fusion_limit=fusion_limit,
            cache=cache,
            reranker=reranker,
        )
        self.vector = self.deps.vector
        self.fulltext = self.deps.fulltext
        self.llm = self.deps.llm
        self.known_entities = self.deps.known_entities or []
        self.parallel = self.config.parallel
        self.fusion_method = self.config.fusion_method
        self.fusion_k = self.config.fusion_k
        self.fusion_limit = self.config.fusion_limit
        self.cache = self.config.cache
        from agentic_graphrag.agent.tools import default_retrieval_tools

        # Every tool call goes through this registry (refactor §1.2).
        self.tools = tools if tools is not None else default_retrieval_tools()
        self.reranker = self.config.reranker
        self.health = self.deps.health or ChannelHealth()

    def run(
        self,
        sub_question: str,
        *,
        entities_hint: list[str] | None = None,
        allow_llm: bool = True,
        tenant_id: str | None = None,
    ) -> tuple[list[Candidate], list[ToolCallTrace]]:
        generation = self.cache.index_token(tenant_id) if self.cache else None
        specs = self._choose_tools(sub_question, entities_hint or [], allow_llm=allow_llm)
        tools_key = ",".join(sorted(s.tool for s in specs))
        if self.config.cache_policy:
            tools_key += "|" + self.config.cache_policy
        # Cache keys are tenant-scoped (BL-04), so tenant-scoped runs no longer
        # have to bypass the cache to stay isolated.
        if self.cache is not None:
            cached = self.cache.get_retrieval(
                sub_question,
                tools_key,
                tenant_id=tenant_id,
                index_token=generation,
            )
            if cached is not None:
                return cache_hit_result(self.visible(cached, tenant_id), tools_key)

        evidence, traces = run_tool_specs(self, specs, sub_question, tenant_id=tenant_id)
        fused = fuse_and_cache(
            self,
            evidence,
            sub_question,
            tools_key=tools_key,
            tenant_id=tenant_id,
            index_token=generation,
        )
        return fused, traces

    def visible(self, candidates: list[Candidate], tenant_id: str | None = None) -> list[Candidate]:
        return filter_visible_candidates(
            candidates,
            self.deps.visibility or AllVisible(),
            tenant_id or self.deps.tenant_id or "default",
        )

    def resolve_entities(self, text: str, hint: list[str] | None = None) -> list[str]:
        base = list(hint or [])
        mentions = [
            link_ambiguous_mention(
                m, self.known_entities, self.graph.store, tenant_id=self.deps.tenant_id
            )
            for m in extract_entity_mentions(text, self.known_entities)
        ]
        ordered: list[str] = []
        seen: set[str] = set()
        for name in base + mentions:
            if is_stopword_entity(name):
                continue
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            ordered.append(name)
        return ordered

    def _choose_tools(
        self,
        sub_question: str,
        entities_hint: list[str],
        *,
        allow_llm: bool,
    ) -> list[ToolCallSpec]:
        return choose_tools(self, sub_question, entities_hint, allow_llm=allow_llm)

    def _heuristic(self, sub_question: str, entities_hint: list[str]) -> list[ToolCallSpec]:
        return build_heuristic(self, sub_question, entities_hint)

    def _dispatch(
        self, tool: RetrievalTool | ExternalToolName, args: dict[str, Any], sub_question: str
    ) -> list[Candidate]:
        return dispatch(self, tool, args, sub_question=sub_question)

    def _run_parallel(
        self, specs: list[ToolCallSpec], sub_question: str
    ) -> list[tuple[ToolCallSpec, list[Candidate], str | None]]:
        from agentic_graphrag.agent.executor_dispatch import _run_parallel

        return _run_parallel(self, specs, sub_question)


def _merge_config(
    config: ExecutorConfig | None,
    *,
    parallel: bool | None,
    fusion_method: FusionMethod | None,
    fusion_k: int | None,
    fusion_limit: int | None,
    cache: RetrievalCache | None,
    reranker: Reranker | None,
) -> ExecutorConfig:
    base = config or ExecutorConfig()
    return ExecutorConfig(
        parallel=base.parallel if parallel is None else parallel,
        fusion_method=base.fusion_method if fusion_method is None else fusion_method,
        fusion_k=base.fusion_k if fusion_k is None else fusion_k,
        fusion_limit=base.fusion_limit if fusion_limit is None else fusion_limit,
        cache=base.cache if cache is None else cache,
        reranker=base.reranker if reranker is None else reranker,
        candidate_pool=base.candidate_pool,
        llm_only=base.llm_only,
        cache_policy=base.cache_policy,
    )


def _split(text: str) -> tuple[str, str]:
    return split_prompt(text)


def _extract_quoted_or_capitals(text: str) -> list[str]:
    """Back-compat alias used by older tests / imports."""
    return extract_entity_mentions(text)
