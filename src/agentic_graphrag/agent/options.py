"""Shared option dataclasses for agent loop entrypoints (param-limit hygiene)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from agentic_graphrag.agent.graph_types import AgentCheckpointer
from agentic_graphrag.config_agent import AgentConfig
from agentic_graphrag.core.enums import CriticMode
from agentic_graphrag.core.evidence import Candidate

if TYPE_CHECKING:
    from agentic_graphrag.agent.executor import Executor
    from agentic_graphrag.agent.guardrails import GuardrailConfig
    from agentic_graphrag.config_query import QueryTierConfig
    from agentic_graphrag.core.deadline import QueryDeadline
    from agentic_graphrag.core.ports.llm import LLMClient
    from agentic_graphrag.governance.budget import BudgetTracker


@dataclass(frozen=True)
class AgentDeps:
    """Core runtime wiring: executor + LLM + guardrails (+ optional budget)."""

    executor: Executor
    llm: LLMClient | None
    guard_cfg: GuardrailConfig
    budget: BudgetTracker | None = None


@dataclass(frozen=True)
class AgentRunOptions:
    """Keyword options for :func:`run_agentic_query`."""

    guard_cfg: GuardrailConfig | None = None
    budget: BudgetTracker | None = None
    allow_llm: bool = True
    recursion_limit: int | None = None
    checkpointer: AgentCheckpointer | None = None
    thread_id: str | None = None
    tenant_id: str = ""
    agent_config: AgentConfig | None = None
    resume: bool = False


@dataclass(frozen=True)
class QueryOptions(AgentRunOptions):
    """Keyword options for :func:`run_query` (triage + agentic)."""

    force_agentic: bool = False
    enable_triage: bool = True
    known_entities: list[str] | None = None
    query_id: str | None = None
    # Tier policy (plan C-01/C-02). ``fast_preference`` = explicit Fast Answer.
    fast_preference: bool = False
    requested_mode: str = ""
    tiers: QueryTierConfig | None = None
    deadline: QueryDeadline | None = None
    # Drops evidence whose chunk is disabled/obsolete (plan C-04); None = all visible.
    visibility: Callable[[list[Candidate]], list[Candidate]] | None = None
    # Convert-to-Deep: still-visible evidence carried from the fast source query.
    seed_evidence: list[Candidate] | None = None


@dataclass
class CritiqueContext:
    """Inputs for :func:`critique` (beyond the LLM provider)."""

    question: str
    sub_question: str
    evidence: list[Candidate]
    explored_paths: list[str] = field(default_factory=list)
    hop: int = 1
    max_hops: int = 5
    remaining_subquestions: int = 0
    excluded_hypotheses: list[str] = field(default_factory=list)
    critic_mode: CriticMode = CriticMode.PLANNED
