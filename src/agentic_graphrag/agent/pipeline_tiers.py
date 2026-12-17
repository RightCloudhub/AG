"""Tier routing for the query pipeline: Direct / Fast Answer / Deep (plan L-01…L-03).

Rules decide first; an optional, time-bounded light classifier handles
ambiguous questions; anything uncertain routes conservatively to Deep. Fast
attempts that cannot release escalate with their evidence, spend and the
original deadline. Every final chain carries ``metadata.execution`` (C-02).
"""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from typing import TYPE_CHECKING, Any, cast

from agentic_graphrag.agent.fast_policy import FastAttempt, FastRequest, run_fast_attempt
from agentic_graphrag.agent.loop_stream_events import EVENT_FINAL_CHAIN, fast_path_step_events
from agentic_graphrag.agent.pipeline_usage import (
    entry_client,
    entry_meter,
    fast_limit,
    multi_enabled,
)
from agentic_graphrag.agent.triage import Route, TriageResult, classify_with_llm, triage
from agentic_graphrag.agent.triage_multi import live_metadata, summary_route
from agentic_graphrag.config_query import QueryTierConfig
from agentic_graphrag.core.constants import MILLISECONDS_PER_SECOND
from agentic_graphrag.core.deadline import phase_deadline
from agentic_graphrag.core.enums import RetrievalChannel, StreamEvent
from agentic_graphrag.core.reasoning import ReasoningChain
from agentic_graphrag.observability.context import submit_with_context
from agentic_graphrag.observability.degradation import REASON_LLM_UNAVAILABLE, record_degradation

if TYPE_CHECKING:
    from agentic_graphrag.agent.pipeline import _StreamCtx
    from agentic_graphrag.core.ports.llm import LLMClient

ENGINE_DIRECT = "direct"
ENGINE_FAST = "fast_hybrid"
ENGINE_REGISTER = "requirement_register"
ENGINE_CLASSIC = "classic_agentic"
ENGINE_OFFLINE = "offline_agentic"
ROUTE_DIRECT = "direct"
EXECUTION_KEY = "execution"
EVENT_ESCALATED = StreamEvent.ESCALATED
_AMBIGUOUS_RULES = frozenset({"default"})
_CLASSIFIER_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="agr-triage")


def tier_config(ctx: _StreamCtx) -> QueryTierConfig:
    if ctx.opts.tiers is not None:
        return ctx.opts.tiers
    from agentic_graphrag.config import get_config

    return get_config().query_tiers


def deep_engine(ctx: _StreamCtx) -> str:
    """Which deep implementation actually runs (register opt-in → classic → offline)."""
    llm_on = ctx.llm is not None and ctx.run_opts.allow_llm
    if not llm_on:
        return ENGINE_OFFLINE
    guard = ctx.run_opts.guard_cfg
    if guard is not None and guard.requirement_register.enabled:
        return ENGINE_REGISTER
    return ENGINE_CLASSIC


def stamp_execution(chain: ReasoningChain, **fields: object) -> ReasoningChain:
    """Merge execution identity fields into ``metadata.execution``."""
    meta = dict(chain.metadata or {})
    current = dict(cast(dict[str, object], meta.get(EXECUTION_KEY) or {}))
    current.update(fields)
    meta[EXECUTION_KEY] = current
    chain.metadata = meta
    return chain


def decide_tier(ctx: _StreamCtx) -> TriageResult:
    """Rules → bounded classifier (ambiguous only) → conservative threshold."""
    if multi_enabled(ctx):
        summary = summary_route(ctx.question)
        if summary is not None:
            return summary
    cfg = tier_config(ctx).routing
    known = (
        ctx.opts.known_entities
        if ctx.opts.known_entities is not None
        else list(ctx.executor.known_entities or [])
    )
    decision = triage(
        ctx.question, None, allow_llm=False, known_entities=known, health=ctx.executor.health
    )
    if decision.rule_hit in _AMBIGUOUS_RULES and cfg.classifier_enabled:
        client = entry_client(ctx, "triage")
        with entry_meter(ctx, "triage", client):
            decision = (
                _bounded_classifier(ctx, known, cfg.classifier_timeout_ms, llm=client) or decision
            )
    if decision.route == Route.FAST_PATH and decision.confidence < cfg.min_fast_confidence:
        return decision.model_copy(
            update={
                "route": Route.AGENTIC,
                "rationale": f"uncertain ({decision.rationale}); conservative deep",
                "rule_hit": f"{decision.rule_hit}+conservative",
            }
        )
    return decision


def _bounded_classifier(
    ctx: _StreamCtx,
    known: list[str],
    timeout_ms: int,
    *,
    llm: LLMClient | None = None,
) -> TriageResult | None:
    client = (llm or ctx.llm) if ctx.opts.allow_llm else None
    if client is None:
        return None
    timeout = timeout_ms / MILLISECONDS_PER_SECOND
    deadline = ctx.opts.deadline
    if deadline is not None:
        fast_left = tier_config(ctx).fast.soft_deadline_ms / MILLISECONDS_PER_SECOND
        bounded = deadline.sub_deadline(min(timeout, max(0.0, fast_left - deadline.elapsed())))
        timeout = bounded if bounded is not None else timeout
        if deadline.stop_reason() or timeout <= 0:
            return None
    with phase_deadline(timeout, parent=deadline) as phase:
        return _classify_bounded(ctx, known, llm=client, timeout=phase.remaining())


def _classify_bounded(
    ctx: _StreamCtx, known: list[str], *, llm: LLMClient, timeout: float
) -> TriageResult | None:
    fut = submit_with_context(
        _CLASSIFIER_POOL,
        classify_with_llm,
        ctx.question,
        llm,
        known_entities=known,
        health=ctx.executor.health,
    )
    try:
        return fut.result(timeout=timeout)
    except FuturesTimeout:
        fut.cancel()
        record_degradation(
            RetrievalChannel.LLM,
            REASON_LLM_UNAVAILABLE,
            error="ClassifierTimeout",
            health=ctx.executor.health,
        )
        return None


def triage_payload(ctx: _StreamCtx, decision: TriageResult) -> dict[str, object]:
    cfg = tier_config(ctx)
    base = (
        live_metadata(ctx.question, decision)
        if ctx.opts.allow_llm
        else decision.model_dump(mode="json")
    )
    return {
        **base,
        "rules_version": cfg.routing.rules_version,
        "policy_version": cfg.policy_version,
        "fast_preference": ctx.opts.fast_preference,
    }


def iter_fast_tier(ctx: _StreamCtx, triage_meta: dict[str, object]) -> Iterator[tuple[str, object]]:
    """One fast attempt; release it or escalate to Deep with evidence + spend."""
    client = entry_client(ctx, "writer")
    with entry_meter(ctx, "writer", client), fast_limit(ctx):
        attempt = run_fast_attempt(_fast_request(ctx, triage_meta, llm=client))
    if not attempt.escalation_reason:
        chain = stamp_execution(
            attempt.chain,
            initial_route=Route.FAST_PATH.value,
            final_route=Route.FAST_PATH.value,
            engine=ENGINE_FAST,
            escalation_reason="",
            phase_ms=attempt.phase_ms,
        )
        yield from fast_path_step_events(list(chain.steps))
        yield EVENT_FINAL_CHAIN, chain
        return
    yield from _escalate(ctx, triage_meta, attempt)


def _fast_request(
    ctx: _StreamCtx, triage_meta: dict[str, object], *, llm: LLMClient | None = None
) -> FastRequest:
    return FastRequest(
        question=ctx.question,
        executor=ctx.executor,
        llm=llm if llm is not None else ctx.llm,
        config=tier_config(ctx).fast,
        allow_llm=ctx.run_opts.allow_llm,
        budget=ctx.run_opts.budget,
        deadline=ctx.opts.deadline,
        tenant_id=ctx.run_opts.tenant_id or None,
        query_id=ctx.opts.query_id,
        triage_meta=triage_meta,
        visibility=ctx.opts.visibility,
    )


def _escalate(
    ctx: _StreamCtx, triage_meta: dict[str, object], attempt: FastAttempt
) -> Iterator[tuple[str, object]]:
    from agentic_graphrag.agent.pipeline import _agentic_with_meta

    engine = deep_engine(ctx)
    yield (
        EVENT_ESCALATED,
        {
            "from": Route.FAST_PATH.value,
            "to": Route.AGENTIC.value,
            "reason": attempt.escalation_reason,
            "engine": engine,
            "inherited_evidence": len(attempt.candidates),
        },
    )
    for etype, payload in _agentic_with_meta(
        ctx, triage_meta, escalated=True, seed_evidence=attempt.candidates
    ):
        if etype == EVENT_FINAL_CHAIN:
            stamp_execution(
                cast(ReasoningChain, payload),
                initial_route=Route.FAST_PATH.value,
                escalation_reason=attempt.escalation_reason,
                phase_ms=attempt.phase_ms,
                fast_attempt=_fast_summary(attempt),
            )
        yield etype, payload


def _fast_summary(attempt: FastAttempt) -> dict[str, Any]:
    return {
        "status": attempt.chain.status.value if attempt.chain.status else "",
        "evidence": len(attempt.candidates),
        "llm_calls": attempt.chain.cost.llm_calls,
        "tokens": attempt.chain.cost.tokens,
    }
