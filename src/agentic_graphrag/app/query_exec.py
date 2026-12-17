"""Per-request query identity shared by the JSON and SSE paths (plan C-01/C-02/L-06).

One :class:`QueryExecution` is created before cache or dependency work. It holds
the resolved tier policy, the query ID and the single wall-clock deadline, so
both transports behave identically and no shared configuration is mutated.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from agentic_graphrag.agent.guardrails import GuardrailConfig
from agentic_graphrag.agent.options import QueryOptions
from agentic_graphrag.app.cache_identity import configuration_identity
from agentic_graphrag.app.contracts import QueryRequest
from agentic_graphrag.app.query_boundary import active_deadline, check_active
from agentic_graphrag.app.query_policy import QueryPolicy, resolve_policy
from agentic_graphrag.core.constants import MILLISECONDS_PER_SECOND
from agentic_graphrag.core.deadline import QueryDeadline
from agentic_graphrag.core.evidence import Candidate

if TYPE_CHECKING:
    from agentic_graphrag.agent.executor import Executor
    from agentic_graphrag.app.query_service import QueryService


@dataclass(frozen=True)
class QueryExecution:
    """Immutable identity of one query run."""

    req: QueryRequest
    tenant_id: str
    user_id: str
    policy: QueryPolicy
    deadline: QueryDeadline
    query_id: str
    seed_evidence: tuple[Candidate, ...] = ()
    # Timing marks written as the run progresses (e.g. first_progress_ms).
    marks: dict[str, int] = field(default_factory=dict)
    # Index identity at start; Convert-to-Deep reuses evidence only on an exact match.
    index_generation: str = ""
    # Parent link for a Convert-to-Deep child run (plan L-09).
    conversion: dict[str, object] | None = None

    @property
    def cache_readable(self) -> bool:
        """Legacy force_agentic, global/doc-filtered, and Convert-to-Deep recompute (L-09)."""
        return (
            not self.req.force_agentic
            and self.req.source_query_id is None
            and self.req.strategy != "global"
            and self.req.doc_ids is None
        )


def start_execution(
    svc: QueryService,
    req: QueryRequest,
    *,
    tenant_id: str,
    user_id: str,
    query_id: str | None = None,
    seed_evidence: tuple[Candidate, ...] = (),
    conversion: dict[str, object] | None = None,
    deadline: QueryDeadline | None = None,
) -> QueryExecution:
    """Start the clock and resolve the policy before any cache/dependency work."""
    tiers = svc.cfg.query_tiers
    deadline = deadline or active_deadline(svc, req)
    check_active(deadline)
    policy = resolve_policy(
        req,
        enable_triage=svc.enable_triage,
        policy_version=tiers.policy_version,
        engine_identity=_engine_identity(svc),
    )
    generation = current_generation(svc, tenant_id)
    check_active(deadline)
    return QueryExecution(
        req=req,
        tenant_id=tenant_id,
        user_id=user_id,
        policy=policy,
        deadline=deadline,
        query_id=query_id or str(uuid4()),
        seed_evidence=seed_evidence,
        index_generation=generation,
        conversion=conversion,
    )


def current_generation(svc: QueryService, tenant_id: str) -> str:
    """Index identity recorded on chains: process version + shared tenant generation."""
    cache = svc.retrieval_cache
    shared = svc.bundle.visibility.generation(tenant_id)
    if cache is not None:
        cache.tenant_generation = svc.bundle.visibility.generation
    process = cache.index_version.current() if cache is not None else 0
    return f"{process}:{shared}"


def _engine_identity(svc: QueryService) -> str:
    return configuration_identity(svc.cfg, allow_llm=svc.allow_llm)


def guard_and_budget(svc: QueryService, req: QueryRequest) -> tuple[GuardrailConfig, Any]:
    """Immutable guardrails + a fresh per-query budget; ``timeout_ms`` only shortens the cap."""
    from agentic_graphrag.app.global_query import configure_global_budget

    timeout_override = (
        req.timeout_ms / MILLISECONDS_PER_SECOND if req.timeout_ms is not None else None
    )
    guard_cfg = GuardrailConfig.from_app_config(
        svc.cfg, max_hops=req.max_hops, query_timeout_seconds=timeout_override
    )
    budget = svc.multi_budget.query_tracker() if svc.multi_budget else guard_cfg.budget_tracker()
    configure_global_budget(svc, req, budget)
    return guard_cfg, budget


def bind_deadline(
    guard_cfg: GuardrailConfig, budget: Any, deadline: QueryDeadline
) -> GuardrailConfig:
    """Share the query deadline with guardrails and every metered LLM call."""
    budget.deadline = deadline
    return guard_cfg.with_deadline(deadline)


def query_options(
    svc: QueryService,
    execution: QueryExecution,
    *,
    executor: Executor,
    guard_cfg: GuardrailConfig,
    budget: Any,
) -> QueryOptions:
    policy = execution.policy
    llm_only = bool(executor.config.llm_only)
    return QueryOptions(
        agent_config=svc.cfg.agent,
        query_id=execution.query_id,
        guard_cfg=guard_cfg,
        budget=budget,
        allow_llm=svc.allow_llm,
        force_agentic=policy.force_deep or llm_only,
        enable_triage=policy.triage and not llm_only,
        known_entities=executor.known_entities,
        tenant_id=execution.tenant_id,
        fast_preference=policy.fast_preference and not llm_only,
        requested_mode=policy.requested_mode,
        tiers=svc.cfg.query_tiers,
        deadline=execution.deadline,
        seed_evidence=list(execution.seed_evidence) or None,
    )
