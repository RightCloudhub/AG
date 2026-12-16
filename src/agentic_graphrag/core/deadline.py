"""One wall-clock deadline and cancellation signal per query (plan L-05/L-06).

The deadline is created once, before cache or dependency work, and shared by
the JSON path, the SSE bridge, guardrails and the LLM budget. ``timeout_ms`` can
only shorten the configured cap. Cancellation (client disconnect, hard timeout)
stops *new* dependency calls; calls already in flight finish and their usage is
still recorded against the original query.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

MS_PER_SECOND = 1000.0
CANCEL_DISCONNECT = "client_disconnected"
CANCEL_TIMEOUT = "query_timeout"


class CancelToken:
    """Thread-safe, set-once cancellation flag with a reason."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._reason = ""
        self._lock = threading.Lock()

    def cancel(self, reason: str) -> None:
        with self._lock:
            if not self._event.is_set():
                self._reason = reason
                self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    @property
    def reason(self) -> str:
        return self._reason


def effective_timeout_seconds(timeout_ms: int | None, cap_seconds: float) -> float:
    """Request override in milliseconds, clamped to the configured cap.

    ``cap_seconds <= 0`` means no configured cap; a missing override keeps the cap.
    """
    if timeout_ms is None:
        return float(cap_seconds)
    requested = max(0.0, timeout_ms / MS_PER_SECOND)
    if cap_seconds <= 0:
        return requested
    return min(requested, float(cap_seconds))


@dataclass(frozen=True)
class QueryDeadline:
    """Monotonic start + total budget (0 = unlimited) + shared cancel token."""

    started_at: float
    total_seconds: float
    finalize_reserve_seconds: float = 0.0
    cancel_token: CancelToken = field(default_factory=CancelToken)

    @classmethod
    def start(cls, total_seconds: float, *, finalize_reserve_seconds: float = 0.0) -> QueryDeadline:
        return cls(
            started_at=time.monotonic(),
            total_seconds=max(0.0, float(total_seconds)),
            finalize_reserve_seconds=max(0.0, float(finalize_reserve_seconds)),
        )

    @property
    def limited(self) -> bool:
        return self.total_seconds > 0

    def elapsed(self) -> float:
        return time.monotonic() - self.started_at

    def elapsed_ms(self) -> int:
        return int(self.elapsed() * MS_PER_SECOND)

    def remaining(self) -> float | None:
        """Seconds until the hard deadline, or None when unlimited."""
        if not self.limited:
            return None
        return max(0.0, self.total_seconds - self.elapsed())

    def expired(self) -> bool:
        remaining = self.remaining()
        return remaining is not None and remaining <= 0

    def work_remaining(self) -> float | None:
        """Seconds left for new work, keeping the finalization reserve back.

        The reserve never exceeds half the total, so sub-second overrides still
        leave time to do *some* work before finalizing.
        """
        remaining = self.remaining()
        if remaining is None:
            return None
        reserve = min(self.finalize_reserve_seconds, self.total_seconds / 2)
        return max(0.0, remaining - reserve)

    def work_exhausted(self) -> bool:
        work = self.work_remaining()
        return work is not None and work <= 0

    def cancel(self, reason: str) -> None:
        self.cancel_token.cancel(reason)

    @property
    def cancelled(self) -> bool:
        return self.cancel_token.cancelled

    def stop_reason(self) -> str:
        """Non-empty when no new dependency call may start."""
        if self.cancel_token.cancelled:
            return f"cancelled: {self.cancel_token.reason}"
        if self.expired():
            return f"query_timeout exceeded ({self.elapsed():.1f}s/{self.total_seconds:g}s)"
        return ""

    def sub_deadline(self, seconds: float) -> float | None:
        """Wall-clock budget for a bounded phase: min(phase budget, work remaining)."""
        work = self.work_remaining()
        if work is None:
            return max(0.0, seconds)
        return max(0.0, min(seconds, work))


@dataclass(frozen=True)
class PhaseDeadline:
    """A scoped work limit; expiring it never cancels the original query."""

    expires_at: float

    def remaining(self) -> float:
        return max(0.0, self.expires_at - time.monotonic())


_PHASE: ContextVar[PhaseDeadline | None] = ContextVar("query_phase_deadline", default=None)


def phase_remaining() -> float | None:
    phase = _PHASE.get()
    return phase.remaining() if phase is not None else None


@contextmanager
def phase_deadline(
    seconds: float, *, parent: QueryDeadline | None = None, started_at: float | None = None
) -> Iterator[PhaseDeadline]:
    """Bound providers in copied worker contexts without mutating shared budgets.

    A timed-out classifier retains this limit in its worker, while the caller
    restores its own context and can continue deep work under the original cap.
    """
    now = time.monotonic()
    expires = (now if started_at is None else started_at) + max(0.0, seconds)
    for remaining in (phase_remaining(), parent.work_remaining() if parent else None):
        if remaining is not None:
            expires = min(expires, now + remaining)
    phase = PhaseDeadline(expires)
    token = _PHASE.set(phase)
    try:
        yield phase
    finally:
        _PHASE.reset(token)
