"""Resumable trial runner with retries, abort rule and cost ceiling (B-06, B-08, B-12)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

from agentic_graphrag.eval.public.accounting import UsageLedger
from agentic_graphrag.eval.public.adapters_base import AdapterResult, BenchAdapter, error_result
from agentic_graphrag.eval.public.enums import ArmName, DatasetName, TrialStatus
from agentic_graphrag.eval.public.journal_check import validate_journal
from agentic_graphrag.eval.public.manifest import RunManifest
from agentic_graphrag.eval.public.planning import execution_order
from agentic_graphrag.eval.public.preflight import preflight_blockers as preflight_blockers
from agentic_graphrag.eval.public.records import QuestionInput
from agentic_graphrag.eval.public.spend_guard import AbortRun, SpendGuard
from agentic_graphrag.eval.public.trials import (
    ATTEMPT_END,
    ATTEMPT_INTERRUPTED,
    ATTEMPT_START,
    TRIAL_END,
    TRIAL_START,
    TrialJournal,
    TrialKey,
    TrialState,
)

QuestionLookup = Mapping[tuple[DatasetName, str], QuestionInput]


@dataclass
class RunSummary:
    completed: int = 0
    skipped: int = 0
    aborted: str | None = None


class Runner:
    def __init__(
        self,
        manifest: RunManifest,
        adapters: Mapping[ArmName, BenchAdapter],
        journal: TrialJournal,
        *,
        questions: QuestionLookup,
        sleep: Callable[[float], None] = time.sleep,
        index_usage: Sequence[UsageLedger] = (),
    ) -> None:
        self.manifest = manifest
        self.adapters = adapters
        self.journal = journal
        self.questions = questions
        self.sleep = sleep
        self.states = journal.states()
        self.guard = SpendGuard(manifest)
        self._lock = threading.Lock()
        for usage in index_usage:
            self.guard.add_usage(usage)
        for state in self.states.values():
            for attempt in state.attempt_starts:
                self.guard.add_spend(state.attempt_result(attempt))

    def run(self, keys: Sequence[TrialKey]) -> RunSummary:
        validation = validate_journal(self.journal, self.manifest, keys)
        if validation.errors:
            raise ValueError("; ".join(validation.errors[:5]))
        summary = RunSummary()
        try:
            self.guard.check_ceiling()
            for block in execution_order(self.manifest, keys):
                self._run_block(list(block.keys), summary)
        except AbortRun as exc:
            summary.aborted = str(exc)
        return summary

    def _run_block(self, keys: list[TrialKey], summary: RunSummary) -> None:
        pool = ThreadPoolExecutor(max_workers=self.manifest.execution.workers)
        futures = []
        try:
            futures = [pool.submit(self.run_trial, key) for key in keys]
            for future in as_completed(futures):
                try:
                    completed = future.result()
                    summary.completed += int(completed)
                    summary.skipped += int(not completed)
                except AbortRun as exc:
                    summary.aborted = str(exc)
        except BaseException:
            with self._lock:
                self.guard.reason = self.guard.reason or "run interrupted; stop admission"
            for future in futures:
                future.cancel()
            raise
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
        self.guard.check_ceiling()

    def _record(self, event: str, key: TrialKey, **fields: object) -> None:
        with self._lock:
            self.journal.append(event, key, **fields)

    def run_trial(self, key: TrialKey) -> bool:
        """Complete one trial; ``False`` when it was already finished (resume)."""
        state = self.states.setdefault(key.id, TrialState(key=key))
        if state.done:
            return False
        self.guard.check_ceiling()
        if not state.started:
            self._record(TRIAL_START, key)
            state.started = True
        for attempt in state.dangling():
            self._record(ATTEMPT_INTERRUPTED, key, attempt=attempt)
            state.interrupted.add(attempt)
        n = max(state.attempt_starts, default=0)
        last = state.attempt_result(n) if n else None
        while self._should_attempt(last, n) and not self.guard.reason:
            if last is not None:
                self.sleep(self.manifest.retry.backoff(n))
            n += 1
            last = self._attempt(state, n)
        if last is None:
            self.guard.check_ceiling()
            raise AbortRun("attempt not admitted")
        self._record(TRIAL_END, key, terminal_attempt=n, status=last.status.value)
        state.terminal_attempt = n
        return True

    def _attempt(self, state: TrialState, attempt: int) -> AdapterResult:
        key = state.key
        with self._lock:
            reservation = self.guard.reserve()
        self._record(ATTEMPT_START, key, attempt=attempt)
        state.attempt_starts.append(attempt)
        question = self.questions[(key.dataset, key.question_id)]
        t0 = time.perf_counter()
        try:
            result = self.adapters[key.arm].answer(question, run_seed=key.run_seed)
        except Exception as exc:
            result = error_result(exc, elapsed_ms=(time.perf_counter() - t0) * 1000)
        except BaseException:
            with self._lock:
                self.guard.reason = self.guard.reason or "run interrupted after dispatch"
                self.guard.release(reservation)
            raise
        self._record(ATTEMPT_END, key, attempt=attempt, result=result.model_dump(mode="json"))
        state.results[attempt] = result
        with self._lock:
            self.guard.release(reservation)
            try:
                self.guard.observe(result)
            except AbortRun:
                pass  # Terminalize this dispatched attempt before stopping admission.

        return result

    def _should_attempt(self, last: AdapterResult | None, attempts: int) -> bool:
        if attempts >= self.manifest.retry.max_attempts:
            return False
        if last is None or last.status is TrialStatus.INTERRUPTED:
            return True
        return last.failed and last.error_kind in self.manifest.retry.retry_on
