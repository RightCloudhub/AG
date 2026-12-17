"""QueryPipeline: the single execution path for every query (refactor §1.1).

Router (chitchat → triage) picks Direct / Fast / Deep and yields execution
events; the terminal event is always ``(EVENT_FINAL_CHAIN, chain)``. SSE
consumes the events; non-streaming (:func:`run_pipeline`) drains the same
iterator. Fast → Deep escalation carries the fast path's evidence forward.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import cast

from agentic_graphrag.agent.blackboard import BudgetEntry
from agentic_graphrag.agent.executor import Executor
from agentic_graphrag.agent.loop import resolved_run_opts
from agentic_graphrag.agent.loop_stream_events import (
    EVENT_FINAL_CHAIN,
    EVENT_HOP_DONE,
    EVENT_SUB_QUESTION,
    EVENT_THINKING,
    EVENT_TRIAGE,
)
from agentic_graphrag.agent.options import AgentRunOptions, QueryOptions
from agentic_graphrag.agent.pipeline_direct import direct_route
from agentic_graphrag.agent.pipeline_graph import _initial_state as _initial_state
from agentic_graphrag.agent.pipeline_graph import _iter_agentic
from agentic_graphrag.agent.pipeline_tiers import (
    EVENT_ESCALATED,
    decide_tier,
    deep_engine,
    iter_fast_tier,
    stamp_execution,
    triage_payload,
)
from agentic_graphrag.agent.triage import Route, TriageResult
from agentic_graphrag.agent.triage_multi import forced_route as _entry_triage
from agentic_graphrag.agent.triage_multi import live_metadata
from agentic_graphrag.core.evidence import Candidate
from agentic_graphrag.core.ports.llm import LLMClient
from agentic_graphrag.core.reasoning import ReasoningChain
from agentic_graphrag.prompts import prompt_versions, reset_prompt_versions
from agentic_graphrag.retrieval.fusion import Reranker
from agentic_graphrag.retrieval.rerank_base import CrossEncoderReranker

# Re-export SSE event names for callers that import from this module.
__all__ = [
    "EVENT_ESCALATED",
    "EVENT_FINAL_CHAIN",
    "EVENT_HOP_DONE",
    "EVENT_SUB_QUESTION",
    "EVENT_THINKING",
    "EVENT_TRIAGE",
    "AgentStreamEmptyError",
    "direct_events",
    "iter_query_progress",
    "run_pipeline",
]


class AgentStreamEmptyError(RuntimeError):
    """Raised when LangGraph stream yields no usable state (fail closed)."""


@dataclass(frozen=True)
class _StreamCtx:
    """Bundles question + runtime deps for stream helpers (param-limit hygiene)."""

    question: str
    executor: Executor
    llm: LLMClient | None
    opts: QueryOptions
    run_opts: AgentRunOptions
    entry_usage: list[BudgetEntry] = field(default_factory=list)


def iter_query_progress(
    question: str,
    executor: Executor,
    llm: LLMClient | None,
    *,
    options: QueryOptions | None = None,
) -> Iterator[tuple[str, object]]:
    """Yield (event, payload); terminal event is ``(EVENT_FINAL_CHAIN, chain)``.

    The final chain carries ``metadata.prompt_versions`` (refactor §5.4).
    """
    reset_prompt_versions()
    events = _route(question, executor, llm, options=options)
    for etype, payload in _with_rerank_telemetry(events, executor.reranker):
        if etype == EVENT_FINAL_CHAIN and isinstance(payload, ReasoningChain):
            _finish_identity(payload, options)
        yield etype, payload


def _finish_identity(chain: ReasoningChain, options: QueryOptions | None) -> None:
    opts = options or QueryOptions()
    if opts.query_id:
        chain.query_id = opts.query_id
    used = prompt_versions()
    if used:
        chain.metadata = {**(chain.metadata or {}), "prompt_versions": used}
    stamp_execution(
        chain,
        requested_mode=opts.requested_mode or "omitted",
        fast_preference=opts.fast_preference,
        policy_version=(opts.tiers.policy_version if opts.tiers is not None else ""),
    )


def _route(
    question: str,
    executor: Executor,
    llm: LLMClient | None,
    *,
    options: QueryOptions | None = None,
) -> Iterator[tuple[str, object]]:
    """Router: chitchat (Direct) → triage → Fast or Deep strategy."""
    opts = options or QueryOptions()
    direct, question = direct_route(question, allow_llm=opts.allow_llm)
    if direct is not None:
        yield from direct
        return
    ctx = _StreamCtx(
        question=question,
        executor=executor,
        llm=llm,
        opts=opts,
        run_opts=resolved_run_opts(opts),
    )
    if opts.resume or not opts.enable_triage or opts.force_agentic:
        yield from _stream_force_or_no_triage(ctx)
        return
    yield from _stream_with_triage(ctx)


def direct_events(
    question: str, *, options: QueryOptions | None = None
) -> list[tuple[str, object]] | None:
    """Events for a question answered without dependencies, else None (plan L-03).

    Drivers call this before building per-query retrieval dependencies.
    """
    opts = options or QueryOptions()
    events, _ = direct_route(question, allow_llm=opts.allow_llm)
    if events is None:
        return None
    for etype, payload in events:
        if etype == EVENT_FINAL_CHAIN and isinstance(payload, ReasoningChain):
            _finish_identity(payload, options)
    return events


def run_pipeline(
    question: str,
    executor: Executor,
    llm: LLMClient | None,
    *,
    options: QueryOptions | None = None,
) -> ReasoningChain:
    """Non-streaming entry: drain :func:`iter_query_progress` to its final chain."""
    return drain(iter_query_progress(question, executor, llm, options=options))


def drain(events: Iterator[tuple[str, object]]) -> ReasoningChain:
    final: ReasoningChain | None = None
    for etype, payload in events:
        if etype == EVENT_FINAL_CHAIN:
            final = cast(ReasoningChain, payload)
    if final is None:
        raise AgentStreamEmptyError("query pipeline produced no final chain")
    return final


def iter_agentic(
    question: str,
    executor: Executor,
    llm: LLMClient | None,
    *,
    run_opts: AgentRunOptions,
) -> Iterator[tuple[str, object]]:
    """Deep strategy only (no router), for callers that force the agentic loop."""
    ctx = _StreamCtx(
        question=question,
        executor=executor,
        llm=llm,
        opts=QueryOptions(),
        run_opts=run_opts,
    )
    yield from _with_rerank_telemetry(_iter_agentic(ctx), executor.reranker)


def _with_rerank_telemetry(
    events: Iterator[tuple[str, object]], reranker: Reranker | None
) -> Iterator[tuple[str, object]]:
    if isinstance(reranker, CrossEncoderReranker):
        reranker.reset_run()
    for etype, payload in events:
        if (
            etype == EVENT_FINAL_CHAIN
            and isinstance(payload, ReasoningChain)
            and isinstance(reranker, CrossEncoderReranker)
        ):
            payload.metadata["rerank"] = reranker.telemetry()
            payload.metadata["rerank_degraded"] = bool(reranker.fallbacks)
        yield etype, payload


def _stream_force_or_no_triage(ctx: _StreamCtx) -> Iterator[tuple[str, object]]:
    # Contract stability: clients always see a triage frame first — including
    # when triage is disabled, which previously emitted no frame at all (BL-11).
    decision = _entry_triage(force_agentic=ctx.opts.force_agentic)
    yield EVENT_TRIAGE, _triage_metadata(ctx, decision)
    for etype, payload in _iter_agentic(ctx, seed_evidence=ctx.opts.seed_evidence):
        if etype != EVENT_FINAL_CHAIN:
            yield etype, payload
            continue
        chain = _stamp_deep(ctx, cast(ReasoningChain, payload))
        if ctx.opts.force_agentic:
            chain.metadata = {**(chain.metadata or {}), "force_agentic": True}
        yield EVENT_FINAL_CHAIN, chain


def _stamp_deep(ctx: _StreamCtx, chain: ReasoningChain) -> ReasoningChain:
    meta = (chain.metadata or {}).get("execution") or {}
    initial = meta.get("initial_route") if isinstance(meta, dict) else None
    return stamp_execution(
        chain,
        initial_route=initial or Route.AGENTIC.value,
        final_route=Route.AGENTIC.value,
        engine=deep_engine(ctx),
        escalation_reason="",
    )


def _stream_with_triage(ctx: _StreamCtx) -> Iterator[tuple[str, object]]:
    decision = decide_tier(ctx)
    triage_meta = triage_payload(ctx, decision)
    yield EVENT_TRIAGE, triage_meta
    if decision.route == Route.FAST_PATH:
        yield from iter_fast_tier(ctx, triage_meta)
        return
    yield from _agentic_with_meta(ctx, triage_meta)


def _triage_metadata(ctx: _StreamCtx, decision: TriageResult) -> dict[str, object]:
    if ctx.opts.allow_llm:
        return live_metadata(ctx.question, decision)
    return decision.model_dump(mode="json")


def _agentic_with_meta(
    ctx: _StreamCtx,
    triage_meta: dict[str, object],
    *,
    escalated: bool = False,
    seed_evidence: list[Candidate] | None = None,
) -> Iterator[tuple[str, object]]:
    for etype, payload in _iter_agentic(ctx, seed_evidence=seed_evidence):
        if etype != EVENT_FINAL_CHAIN:
            yield etype, payload
            continue
        chain = cast(ReasoningChain, payload)
        meta = {**(chain.metadata or {}), "triage": triage_meta}
        if escalated:
            meta["escalated_from_fast_path"] = True
            meta["inherited_evidence"] = len(seed_evidence or [])
        chain.metadata = meta
        yield EVENT_FINAL_CHAIN, _stamp_deep(ctx, chain)
