"""Explicit retrieval specification → channel dispatch → RRF → rerank (plan L-01/R-01).

The fast tier and the retrieval tester call this instead of the heuristic
tool selection, so "fast" always means vector + BM25 (+ the configured
reranker) and the tester shows exactly the stages production ran. Every tool
call still goes through the executor's ``ToolRegistry``.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from agentic_graphrag.agent.executor_dispatch import _record_tool_failure, dispatch
from agentic_graphrag.core.constants import DEFAULT_RRF_K
from agentic_graphrag.core.enums import FusionMethod, RetrievalTool, ToolArgument
from agentic_graphrag.core.evidence import Candidate
from agentic_graphrag.governance.budget import PhaseDeadlineExceeded
from agentic_graphrag.observability.context import submit_with_context
from agentic_graphrag.retrieval.fusion import Reranker, fuse_candidates
from agentic_graphrag.retrieval.snapshot import (
    CHANNEL_FULLTEXT,
    CHANNEL_GRAPH,
    CHANNEL_VECTOR,
    STATUS_FAILED,
    STATUS_OK,
    STATUS_SKIPPED,
    STATUS_UNAVAILABLE,
    ChannelRun,
    RerankRun,
    RetrievalSnapshot,
)

if TYPE_CHECKING:
    from agentic_graphrag.agent.executor import Executor

MS_PER_SECOND = 1000.0
DEFAULT_CHANNEL_TOP_K = 20
DEFAULT_FINAL_K = 8
DEFAULT_GRAPH_HOPS = 2
MAX_GRAPH_ANCHORS = 4
_CHANNEL_TOOLS = {
    CHANNEL_VECTOR: RetrievalTool.VECTOR_SEARCH,
    CHANNEL_FULLTEXT: RetrievalTool.FULLTEXT_SEARCH,
}
Visibility = Callable[[list[Candidate]], list[Candidate]]


@dataclass(frozen=True)
class RetrievalSpec:
    """What to retrieve; overrides apply to this call only."""

    query: str
    channels: tuple[str, ...] = (CHANNEL_VECTOR, CHANNEL_FULLTEXT)
    top_k: int = DEFAULT_CHANNEL_TOP_K
    final_k: int = DEFAULT_FINAL_K
    rrf_k: int = DEFAULT_RRF_K
    reranker: Reranker | None = None
    rerank_kind: str = "none"
    graph_anchors: tuple[str, ...] = ()
    graph_hops: int = DEFAULT_GRAPH_HOPS


def run_retrieval(
    executor: Executor,
    spec: RetrievalSpec,
    *,
    tenant_id: str | None = None,
    visibility: Visibility | None = None,
) -> RetrievalSnapshot:
    """Run each requested channel in parallel, fuse with RRF, then rerank."""
    runs = _run_channels(executor, spec, tenant_id=tenant_id)
    hidden = 0
    if visibility is not None:
        runs, hidden = _apply_visibility(runs, visibility)
    lists = [run.hits for run in runs if run.hits]
    fused = fuse_candidates(*lists, query=spec.query, method=FusionMethod.RRF, k=spec.rrf_k)
    reranked, rerank = _rerank(spec, fused)
    return RetrievalSnapshot(
        query=spec.query,
        channels=runs,
        fused=fused,
        reranked=reranked,
        final=reranked[: spec.final_k],
        rerank=rerank,
        rrf_k=spec.rrf_k,
        config=_spec_config(spec),
        hidden_by_visibility=hidden,
    )


def _spec_config(spec: RetrievalSpec) -> dict[str, Any]:
    return {
        "channels": list(spec.channels),
        "top_k": spec.top_k,
        "final_k": spec.final_k,
        "rrf_k": spec.rrf_k,
        "rerank": spec.rerank_kind,
        "graph_anchors": list(spec.graph_anchors),
        "graph_hops": spec.graph_hops,
    }


def _run_channels(
    executor: Executor, spec: RetrievalSpec, *, tenant_id: str | None
) -> list[ChannelRun]:
    with ThreadPoolExecutor(max_workers=max(1, len(spec.channels))) as pool:
        futures = [
            submit_with_context(pool, _run_channel, executor, spec, name, tenant_id=tenant_id)
            for name in spec.channels
        ]
        return [f.result() for f in futures]


def _run_channel(
    executor: Executor, spec: RetrievalSpec, name: str, *, tenant_id: str | None
) -> ChannelRun:
    calls = _channel_calls(executor, spec, name)
    if isinstance(calls, str):
        return ChannelRun(channel=name, status=calls)
    started = time.perf_counter()
    hits: list[Candidate] = []
    try:
        for tool, args in calls:
            hits.extend(
                dispatch(executor, tool, args, sub_question=spec.query, tenant_id=tenant_id)
            )
    except Exception as exc:  # noqa: BLE001 — one failed channel degrades, never 500s
        _record_tool_failure(executor, calls[0][0], exc)
        return ChannelRun(
            channel=name, status=STATUS_FAILED, error=type(exc).__name__, duration_ms=_ms(started)
        )
    return ChannelRun(
        channel=name, status=STATUS_OK, duration_ms=_ms(started), hits=_dedupe(hits)[: spec.top_k]
    )


def _channel_calls(
    executor: Executor, spec: RetrievalSpec, name: str
) -> list[tuple[RetrievalTool, dict[str, Any]]] | str:
    """Tool calls for a channel, or the status string when it cannot run."""
    if name == CHANNEL_VECTOR:
        if executor.vector is None:
            return STATUS_UNAVAILABLE
    elif name == CHANNEL_FULLTEXT:
        if executor.fulltext is None:
            return STATUS_UNAVAILABLE
    elif name == CHANNEL_GRAPH:
        return _graph_calls(executor, spec) or STATUS_SKIPPED
    else:
        return STATUS_UNAVAILABLE
    args: dict[str, Any] = {ToolArgument.QUERY: spec.query, ToolArgument.TOP_K: spec.top_k}
    return [(_CHANNEL_TOOLS[name], args)]


def _graph_calls(
    executor: Executor, spec: RetrievalSpec
) -> list[tuple[RetrievalTool, dict[str, Any]]]:
    anchors = list(spec.graph_anchors) or executor.resolve_entities(spec.query)
    return [
        (
            RetrievalTool.GRAPH_NEIGHBORS,
            {ToolArgument.ENTITY: name, ToolArgument.MAX_HOPS: spec.graph_hops},
        )
        for name in anchors[:MAX_GRAPH_ANCHORS]
    ]


def _dedupe(hits: list[Candidate]) -> list[Candidate]:
    seen: set[str] = set()
    out: list[Candidate] = []
    for hit in hits:
        if hit.id in seen:
            continue
        seen.add(hit.id)
        out.append(hit)
    return out


def _apply_visibility(
    runs: list[ChannelRun], visibility: Visibility
) -> tuple[list[ChannelRun], int]:
    out: list[ChannelRun] = []
    hidden = 0
    for run in runs:
        kept = visibility(list(run.hits))
        hidden += len(run.hits) - len(kept)
        out.append(run.model_copy(update={"hits": kept}))
    return out, hidden


def _rerank(spec: RetrievalSpec, fused: list[Candidate]) -> tuple[list[Candidate], RerankRun]:
    if spec.reranker is None or not fused:
        return list(fused), RerankRun(kind=spec.rerank_kind)
    started = time.perf_counter()
    # Rerankers may reorder the list or annotate candidates in place. Keep the
    # diagnostic's pre-rerank order, scores and nested provenance intact.
    try:
        reranked = spec.reranker.rerank(spec.query, [c.model_copy(deep=True) for c in fused])
    except PhaseDeadlineExceeded:
        # Preserve the completed retrieval for Fast → Deep even if a later
        # rerank batch cannot start. Query cancellation still propagates.
        return list(fused), RerankRun(
            kind=spec.rerank_kind, fallback="PhaseDeadlineExceeded", duration_ms=_ms(started)
        )
    fallback = next(
        (str(c.metadata["rerank_fallback"]) for c in reranked if c.metadata.get("rerank_fallback")),
        None,
    )
    model = getattr(getattr(spec.reranker, "cfg", None), "model", None)
    return reranked, RerankRun(
        kind=spec.rerank_kind,
        model=str(model) if model else None,
        applied=fallback is None,
        fallback=fallback,
        duration_ms=_ms(started),
    )


def _ms(started: float) -> float:
    return round((time.perf_counter() - started) * MS_PER_SECOND, 3)
