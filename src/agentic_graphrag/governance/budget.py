"""Per-query LLM cost / call budget (FR-AG-06, FR-OP-02)."""

from __future__ import annotations

from dataclasses import dataclass, field

from agentic_graphrag.core.deadline import QueryDeadline, phase_remaining


class BudgetExceeded(Exception):
    """Raised when a hard budget guardrail is hit."""

    def __init__(self, reason: str, tracker: BudgetTracker) -> None:
        super().__init__(reason)
        self.reason = reason
        self.tracker = tracker


class DeadlineExceeded(BudgetExceeded):
    """The query deadline passed or the query was cancelled (plan L-06).

    Subclasses :class:`BudgetExceeded` so guardrail handlers that already stop
    the loop on budget trips also stop on the deadline; API drivers map it to a
    timeout instead of a 429.
    """


class PhaseDeadlineExceeded(BudgetExceeded):
    """Only the current phase expired; the original query can still escalate."""


@dataclass
class BudgetTracker:
    max_llm_calls: int = 20
    max_tokens: int = 50_000
    llm_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    # Embedding / rerank calls: metered (cost, observability) but not counted
    # against the chat-call cap that bounds reasoning hops (refactor §5.3).
    embed_calls: int = 0
    embed_tokens: int = 0
    events: list[str] = field(default_factory=list)
    # Shared query deadline: once it passes or the query is cancelled, no new
    # LLM call may start. Recording usage of calls already in flight still works.
    deadline: QueryDeadline | None = None

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def check(self) -> None:
        self.check_deadline()
        self._check_limits()

    def check_deadline(self) -> None:
        reason = self.deadline.stop_reason() if self.deadline is not None else ""
        if reason:
            raise DeadlineExceeded(reason, self)
        remaining = phase_remaining()
        if remaining is not None and remaining <= 0:
            raise PhaseDeadlineExceeded("phase work budget exhausted", self)

    def request_timeout(self, seconds: float) -> float:
        """Clamp a provider call to both its query and scoped phase deadlines."""
        self.check_deadline()
        limits = (phase_remaining(), self.deadline.remaining() if self.deadline else None)
        return min([seconds, *(limit for limit in limits if limit is not None)])

    def _check_limits(self) -> None:
        if self.llm_calls >= self.max_llm_calls:
            raise BudgetExceeded(
                f"max_llm_calls reached ({self.llm_calls}/{self.max_llm_calls})",
                self,
            )
        if self.total_tokens >= self.max_tokens:
            raise BudgetExceeded(
                f"max_tokens reached ({self.total_tokens}/{self.max_tokens})",
                self,
            )

    def record_call(
        self, prompt_tokens: int = 0, completion_tokens: int = 0, *, inflight: bool = False
    ) -> None:
        # Limits only: a call that completed after the deadline still happened,
        # and its usage must stay attributed to this query.
        if not inflight:
            self._check_limits()
        self.llm_calls += 1
        self.prompt_tokens += max(0, prompt_tokens)
        self.completion_tokens += max(0, completion_tokens)
        self.events.append(
            f"call#{self.llm_calls} prompt={prompt_tokens} completion={completion_tokens}"
        )

    def record_embedding(self, tokens: int = 0) -> None:
        """Meter one embedding call: token-capped, but not a chat call."""
        # Admission checked limits before dispatch; actual usage is never dropped.
        self.embed_calls += 1
        self.embed_tokens += max(0, tokens)
        self.prompt_tokens += max(0, tokens)
        self.events.append(f"embed#{self.embed_calls} tokens={tokens}")

    def snapshot(self) -> dict[str, int]:
        return {
            "embed_calls": self.embed_calls,
            "embed_tokens": self.embed_tokens,
            "llm_calls": self.llm_calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
        }
