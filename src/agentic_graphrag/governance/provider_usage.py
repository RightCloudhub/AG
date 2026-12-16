"""Optional per-operation provider ledgers; copied contexts keep concurrent usage scoped.

The durable log records dispatch before I/O and completion afterward. A timeout or
missing provider usage remains unknown, including calls that finish after the caller.
No prompts, responses or credentials are written to this ledger.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class ProviderCharge:
    model_id: str
    kind: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    tokens: int | None = None
    completed: bool = False


@dataclass
class UsageCapture:
    seed: int | None = None
    seed_models: frozenset[str] | None = None
    payload_policy: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    path: Path | None = None
    before_call: Callable[[], None] | None = None
    after_call: Callable[[dict[str, Any]], None] | None = None
    admit_call: Callable[[str, str, Mapping[str, Any]], Callable[[], None]] | None = None
    charges: list[ProviderCharge] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def start(self, model_id: str, kind: str) -> int:
        if self.before_call is not None:
            self.before_call()
        with self._lock:
            index = len(self.charges)
            self.charges.append(ProviderCharge(model_id, kind))
            self._write("dispatch", index)
            return index

    def finish(self, index: int, data: Mapping[str, Any] | None) -> None:
        with self._lock:
            charge = self.charges[index]
            if data is not None:
                _fill(charge, data.get("usage"))
                charge.completed = True
            self._write("completion", index)
            snapshot = asdict(charge)
        if self.after_call is not None:
            self.after_call(snapshot)

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [asdict(charge) for charge in self.charges]

    def _write(self, event: str, index: int) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        row = {"event": event, "call": index, **asdict(self.charges[index])}
        with self.path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(row, sort_keys=True) + "\n")
            file.flush()
            os.fsync(file.fileno())


def _integer(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _fill(charge: ProviderCharge, usage: Any) -> None:
    if not isinstance(usage, dict):
        return
    if charge.kind == "chat":
        charge.prompt_tokens = _integer(usage.get("prompt_tokens"))
        charge.completion_tokens = _integer(usage.get("completion_tokens"))
        if charge.prompt_tokens is not None and charge.completion_tokens is not None:
            charge.tokens = charge.prompt_tokens + charge.completion_tokens
    else:
        charge.tokens = _integer(usage.get("total_tokens", usage.get("prompt_tokens")))


_CAPTURE: ContextVar[UsageCapture | None] = ContextVar("provider_usage", default=None)


@contextmanager
def capture_usage(capture: UsageCapture) -> Iterator[UsageCapture]:
    token = _CAPTURE.set(capture)
    try:
        yield capture
    finally:
        _CAPTURE.reset(token)


@dataclass
class MeasuredCall:
    capture: UsageCapture | None
    index: int = -1
    data: Mapping[str, Any] | None = None

    def complete(self, data: Mapping[str, Any]) -> None:
        self.data = data


@contextmanager
def provider_call(
    model_id: str, kind: str, *, payload: Mapping[str, Any] | None = None
) -> Iterator[MeasuredCall]:
    capture = _CAPTURE.get()
    release = (
        capture.admit_call(model_id, kind, payload or {})
        if capture and capture.admit_call
        else None
    )
    try:
        call = MeasuredCall(capture, capture.start(model_id, kind) if capture else -1)
        try:
            yield call
        finally:
            if capture is not None:
                capture.finish(call.index, call.data)
    finally:
        if release is not None:
            release()


def active_usage_capture() -> UsageCapture | None:
    return _CAPTURE.get()


def with_provider_seed(payload: dict[str, Any]) -> dict[str, Any]:
    capture = _CAPTURE.get()
    if capture is not None and capture.payload_policy is not None:
        payload = capture.payload_policy(payload)
    if (
        capture is not None
        and capture.seed is not None
        and (capture.seed_models is None or payload["model"] in capture.seed_models)
    ):
        return {**payload, "seed": capture.seed}
    return payload
