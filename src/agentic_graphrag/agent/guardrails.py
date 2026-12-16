"""Loop guardrails: hops, LLM calls, tokens, timeout, recursion (FR-AG-06/07, P2-AG-04).

All limits load from ``configs/default.yaml`` → ``AppConfig.guardrails`` via
``GuardrailConfig.from_app_config``. Request-level overrides (e.g. API
``max_hops``) are applied through ``with_overrides`` without mutating global config.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from agentic_graphrag.config_register import RequirementRegisterConfig
from agentic_graphrag.core.constants import DEFAULT_RECURSION_LIMIT
from agentic_graphrag.core.deadline import QueryDeadline
from agentic_graphrag.core.enums import CriticMode
from agentic_graphrag.governance.budget import BudgetExceeded, BudgetTracker

if TYPE_CHECKING:
    from agentic_graphrag.config import AppConfig, GuardrailsConfig


# Answer → executor back-edges per run, and new sub-questions per back-edge.
MAX_ANSWER_RETRIEVALS = 1
MAX_GAP_SUB_QUESTIONS = 2


def min_recursion_limit(max_hops: int) -> int:
    """Minimum LangGraph ``recursion_limit`` so the guards always stop a run first.

    Worst-case supersteps: the planner, an executor+critic pair for every node, and
    one terminal executor visit plus one answer for each pass (first pass and every
    answer back-edge). Nodes are bounded by the breadth budget (``<= max_hops``) plus
    the back-edge's gap nodes, not by hops: parallel siblings share a hop. LangGraph
    raises when the limit is reached without END, so it must exceed the step count.
    """
    hops = max(1, int(max_hops))
    nodes = hops + MAX_GAP_SUB_QUESTIONS * MAX_ANSWER_RETRIEVALS
    passes = 1 + MAX_ANSWER_RETRIEVALS
    return 1 + 2 * nodes + 2 * passes + 1


@dataclass(frozen=True)
class GuardrailConfig:
    """Runtime guardrail limits (immutable snapshot for one query)."""

    max_hops: int = 5
    max_llm_calls: int = 20
    max_tokens: int = 50_000
    # Float so millisecond request overrides survive (plan L-06); 0 disables.
    query_timeout_seconds: float = 60
    recursion_limit: int = DEFAULT_RECURSION_LIMIT
    # Server hard ceiling — request overrides cannot exceed this
    hard_max_hops: int = 20
    # Breadth budget (BL-12): plan nodes, not reasoning depth. One hop executes
    # exactly one sub-question, so a breadth budget above ``max_hops`` can never
    # bind — the hop cap would truncate the plan mid-run instead, which is the
    # failure BL-12 set out to remove. Both constructors clamp it to max_hops.
    max_sub_questions: int = 5
    # BL-12: independent ready DAG nodes are retrieved concurrently and share a hop.
    parallel_branches: bool = True
    max_parallel_branches: int = 3
    critic_mode: CriticMode = CriticMode.PLANNED
    requirement_register: RequirementRegisterConfig = field(
        default_factory=RequirementRegisterConfig
    )
    # The query's shared wall-clock deadline (started before cache/dependency
    # work). When set it replaces the per-Guardrails start time.
    deadline: QueryDeadline | None = None

    @classmethod
    def from_app_config(
        cls,
        cfg: AppConfig | GuardrailsConfig | None = None,
        *,
        max_hops: int | None = None,
        max_llm_calls: int | None = None,
        max_tokens: int | None = None,
        query_timeout_seconds: float | None = None,
        recursion_limit: int | None = None,
    ) -> GuardrailConfig:
        """Build from YAML/app config with optional per-request overrides (P2-AG-04).

        A timeout override can only shorten the configured cap, never extend it.
        """
        from agentic_graphrag.config import AppConfig, get_config

        if cfg is None:
            g = get_config().guardrails
        elif isinstance(cfg, AppConfig):
            g = cfg.guardrails
        else:
            g = cfg  # GuardrailsConfig

        hard = 20
        hops = max_hops if max_hops is not None else g.max_hops
        hops = max(1, min(int(hops), hard))
        rec = recursion_limit if recursion_limit is not None else int(g.recursion_limit)
        # Never ship a recursion_limit that the hop budget can exhaust.
        rec = max(int(rec), min_recursion_limit(hops))

        return cls(
            max_hops=hops,
            max_llm_calls=(max_llm_calls if max_llm_calls is not None else int(g.max_llm_calls)),
            max_tokens=(max_tokens if max_tokens is not None else int(g.max_tokens_per_query)),
            query_timeout_seconds=_clamped_timeout(
                query_timeout_seconds, float(g.query_timeout_seconds)
            ),
            recursion_limit=rec,
            hard_max_hops=hard,
            max_sub_questions=max(1, min(int(g.max_sub_questions), hops)),
            parallel_branches=bool(g.parallel_branches),
            max_parallel_branches=max(1, int(g.max_parallel_branches)),
            critic_mode=CriticMode(g.critic_mode),
            requirement_register=g.requirement_register.model_copy(deep=True),
        )

    def with_overrides(
        self,
        *,
        max_hops: int | None = None,
        max_llm_calls: int | None = None,
        max_tokens: int | None = None,
        query_timeout_seconds: float | None = None,
        recursion_limit: int | None = None,
    ) -> GuardrailConfig:
        hops = self.max_hops if max_hops is None else max(1, min(int(max_hops), self.hard_max_hops))
        rec = self.recursion_limit if recursion_limit is None else int(recursion_limit)
        rec = max(rec, min_recursion_limit(hops))
        return replace(
            self,
            max_hops=hops,
            max_llm_calls=self.max_llm_calls if max_llm_calls is None else int(max_llm_calls),
            max_tokens=self.max_tokens if max_tokens is None else int(max_tokens),
            query_timeout_seconds=_clamped_timeout(
                query_timeout_seconds, float(self.query_timeout_seconds)
            ),
            recursion_limit=rec,
            # A request that lowers max_hops lowers the breadth budget with it,
            # or the plan would again outrun the hops available to run it.
            max_sub_questions=min(self.max_sub_questions, hops),
        )

    def with_deadline(self, deadline: QueryDeadline | None) -> GuardrailConfig:
        return replace(self, deadline=deadline)

    def budget_tracker(self) -> BudgetTracker:
        return BudgetTracker(
            max_llm_calls=self.max_llm_calls, max_tokens=self.max_tokens, deadline=self.deadline
        )


def _clamped_timeout(override: float | None, cap: float) -> float:
    if override is None:
        return cap
    if cap <= 0:
        return float(override)
    return min(float(override), cap)


@dataclass
class GuardrailState:
    hop: int = 0
    tripped: bool = False
    reason: str = ""
    started_at: float = 0.0
    # How many sub-questions the plan holds — lets the hop message say whether
    # the budget went on depth or on breadth (BL-12).
    planned_subquestions: int = 0


class Guardrails:
    def __init__(self, config: GuardrailConfig, budget: BudgetTracker | None = None) -> None:
        self.config = config
        self.budget = budget or config.budget_tracker()
        self.state = GuardrailState(started_at=time.monotonic())

    def note_plan_breadth(self, planned: int) -> None:
        """Record the planned sub-question count for breadth-vs-depth reporting."""
        self.state.planned_subquestions = max(self.state.planned_subquestions, int(planned))

    def on_hop_start(self) -> None:
        self.state.hop += 1
        self._check()

    def check_branch(self) -> None:
        """Timeout/budget check for a parallel branch at the current hop (BL-12)."""
        self._check()

    def _check(self) -> None:
        if self.state.hop > self.config.max_hops:
            self.state.tripped = True
            self.state.reason = self._hop_limit_reason()
            return
        if self._deadline_tripped():
            return
        # Wall-clock timeout (P3 / F9 fix)
        if self.config.query_timeout_seconds > 0 and self.state.started_at > 0:
            elapsed = time.monotonic() - self.state.started_at
            if elapsed > self.config.query_timeout_seconds:
                self.state.tripped = True
                limit = self.config.query_timeout_seconds
                self.state.reason = f"query_timeout exceeded ({elapsed:.1f}s/{limit:g}s)"
                return
        try:
            self.budget.check()
        except BudgetExceeded as exc:
            self.state.tripped = True
            self.state.reason = str(exc.reason)

    def _deadline_tripped(self) -> bool:
        """Stop new work when cancelled or when only the finalization reserve is left."""
        deadline = self.config.deadline
        if deadline is None:
            return False
        reason = deadline.stop_reason()
        if not reason and deadline.work_exhausted():
            reason = (
                f"query_timeout exceeded ({deadline.elapsed():.1f}s/"
                f"{deadline.total_seconds:g}s, finalization reserve)"
            )
        if not reason:
            return False
        self.state.tripped = True
        self.state.reason = reason
        return True

    def _hop_limit_reason(self) -> str:
        """One hop = one executed sub-question, so the cap can be a breadth stop.

        Reporting it as "max_hops exceeded" alone read as "reasoning too deep"
        when the real cause was "too many sub-questions" (BL-12).
        """
        limit = self.config.max_hops
        base = f"max_hops exceeded ({self.state.hop}/{limit})"
        planned = self.state.planned_subquestions
        if planned > limit:
            return f"{base}; breadth stop: {planned} planned sub-questions > {limit} hop budget"
        return f"{base}; depth stop"

    def status_text(self) -> str:
        if self.state.tripped:
            return f"tripped: {self.state.reason}"
        return (
            f"ok hop={self.state.hop}/{self.config.max_hops} "
            f"llm_calls={self.budget.llm_calls}/{self.config.max_llm_calls} "
            f"tokens={self.budget.total_tokens}/{self.config.max_tokens} "
            f"timeout_s={self.config.query_timeout_seconds} "
            f"recursion_limit={self.config.recursion_limit}"
        )

    def fallback_summary(self, explored_paths: list[str] | None = None) -> str:
        """Message used when guardrails trip (FR-AG-06/07 partial/no-answer path)."""
        paths = explored_paths or []
        path_txt = "; ".join(paths[:20]) if paths else "(none)"
        return (
            f"Guardrail stop: {self.state.reason or self.status_text()}. "
            f"Explored paths: {path_txt}."
        )
