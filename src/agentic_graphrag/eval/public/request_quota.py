"""Reserve a conservative provider-call bound before sending a billable request.

UTF-8 bytes bound byte-BPE input tokens; chat framing has explicit headroom.
Provider max_tokens bounds generation. Actual receipts remain the reported usage.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from agentic_graphrag.eval.public.accounting import ledger_from_calls, provider_money
from agentic_graphrag.eval.public.manifest_models import PricePoint
from agentic_graphrag.eval.public.spend_guard import AbortRun
from agentic_graphrag.governance.provider_usage import UsageCapture

Limits = Mapping[str, int | float | None]
FRAME_TOKEN_HEADROOM = 16
DEFAULT_OUTPUT_TOKENS = 2048


def request_bound(payload: Mapping[str, Any], kind: str) -> tuple[int, int]:
    if kind == "chat":
        messages = payload.get("messages", [])
        content = {
            key: payload[key] for key in ("messages", "tools", "response_format") if key in payload
        }
        tokens = len(json.dumps(content, ensure_ascii=False).encode())
        tokens += len(messages) * FRAME_TOKEN_HEADROOM
        return tokens + FRAME_TOKEN_HEADROOM, int(payload.get("max_tokens", DEFAULT_OUTPUT_TOKENS))
    texts = payload.get("input", payload.get("texts", []))
    if isinstance(texts, str):
        texts = [texts]
    return sum(len(str(text).encode()) for text in texts) + len(
        str(payload.get("query", "")).encode()
    ), 0


@dataclass
class RequestQuota:
    max_tokens: int
    prices: Sequence[PricePoint] = ()
    remaining: Callable[[], Limits] | None = None
    tokens: int = 0
    pending_tokens: int = 0
    pending_money: float = 0
    unknown: bool = False
    _lock: threading.RLock = field(default_factory=threading.RLock)

    def admit(self, model: str, kind: str, payload: Mapping[str, Any]) -> Callable[[], None]:
        prompt, completion = request_bound(payload, kind)
        tokens = prompt + completion
        amount = self._money_bound(model, kind, prompt=prompt, completion=completion)
        with self._lock:
            if self.unknown:
                raise AbortRun("unknown provider spend; no new calls admitted")
            limits = (
                self.remaining() if self.remaining else {"tokens": self.max_tokens - self.tokens}
            )
            self._check_limits(limits, tokens=tokens, amount=amount)
            self.pending_tokens += tokens
            self.pending_money += amount or 0

        def release() -> None:
            with self._lock:
                self.pending_tokens -= tokens
                self.pending_money -= amount or 0

        return release

    def _check_limits(self, limits: Limits, *, tokens: int, amount: float | None) -> None:
        available = limits.get("tokens")
        if available is not None and tokens + self.pending_tokens > available:
            raise AbortRun("provider token ceiling cannot cover this request")
        money = limits.get("money")
        if money is not None and (amount is None or amount + self.pending_money > money):
            raise AbortRun("money ceiling cannot cover this provider request")

    def observe(self, row: dict[str, Any]) -> None:
        with self._lock:
            usage = ledger_from_calls([row])
            self.unknown |= usage.provider_tokens is None
            self.tokens += usage.provider_tokens or 0

    def _money_bound(self, model: str, kind: str, *, prompt: int, completion: int) -> float | None:
        usage = ledger_from_calls(
            [
                {
                    "model_id": model,
                    "kind": kind,
                    "prompt_tokens": prompt,
                    "completion_tokens": completion,
                    "tokens": prompt + completion,
                    "completed": True,
                }
            ]
        )
        return provider_money(usage, self.prices)


def attach_quota(capture: UsageCapture, quota: RequestQuota) -> None:
    previous = capture.after_call

    def observe(row: dict[str, Any]) -> None:
        quota.observe(row)
        if previous is not None:
            previous(row)

    capture.admit_call = quota.admit
    capture.after_call = observe
