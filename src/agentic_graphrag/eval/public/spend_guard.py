"""Admission and accounting for query and index spend, including unknown attempts."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from agentic_graphrag.eval.public.accounting import UsageLedger, provider_money
from agentic_graphrag.eval.public.adapters_base import AdapterResult
from agentic_graphrag.eval.public.enums import RunKind
from agentic_graphrag.eval.public.manifest import RunManifest


class AbortRun(RuntimeError):
    """Stop admission; preserve every dispatched attempt and any late spend."""


@dataclass
class SpendGuard:
    manifest: RunManifest
    tokens: int = 0
    money_spent: float = 0.0
    unknown_attempts: int = 0
    unknown_money: int = 0
    reserved_tokens: int = 0
    reserved_money: float = 0.0
    reason: str | None = None
    recent: deque[bool] = field(default_factory=deque)

    def add_usage(self, usage: UsageLedger) -> None:
        total = usage.provider_tokens
        if total is None:
            self.unknown_attempts += 1
            self.tokens += sum(c.tokens or 0 for c in usage.charges or ())
        else:
            self.tokens += total
        amount = provider_money(usage, self.manifest.prices)
        if amount is None:
            self.unknown_money += 1
        else:
            self.money_spent += amount

    def add_spend(self, result: AdapterResult) -> None:
        self.add_usage(result.usage)

    def observe(self, result: AdapterResult) -> None:
        rule = self.manifest.ceiling.abort
        self.recent.append(result.error_kind in rule.error_kinds)
        while len(self.recent) > rule.window:
            self.recent.popleft()
        self.add_spend(result)
        if (
            len(self.recent) == rule.window
            and sum(self.recent) / rule.window >= rule.max_error_rate
        ):
            self.reason = (
                f"provider error rate >= {rule.max_error_rate:.0%} over {rule.window} attempts"
            )
        self.check_ceiling()

    def check_ceiling(self) -> None:
        self.reason = self.reason or self._unknown_reason() or self._ceiling_reason()
        if self.reason:
            raise AbortRun(self.reason)

    def _unknown_reason(self) -> str | None:
        ceiling = self.manifest.ceiling
        bounded = ceiling.provider_tokens is not None or ceiling.money is not None
        if self.unknown_attempts and (bounded or self.manifest.run_kind is not RunKind.FIXTURE):
            return "unknown provider spend; reconcile the usage ledger before resuming"
        if ceiling.money is not None and self.unknown_money:
            return "unknown monetary spend or missing model prices"
        return None

    def _ceiling_reason(self) -> str | None:
        ceiling = self.manifest.ceiling
        if ceiling.provider_tokens is not None and self.tokens >= ceiling.provider_tokens:
            return f"provider token ceiling reached ({self.tokens})"
        if ceiling.money is not None and self.money_spent >= ceiling.money:
            return f"money ceiling reached ({self.money_spent:.2f})"
        return None

    def remaining_limits(self) -> dict[str, int | float | None]:
        self.check_ceiling()
        ceiling = self.manifest.ceiling
        return {
            "tokens": None
            if ceiling.provider_tokens is None
            else ceiling.provider_tokens - self.tokens - self.reserved_tokens,
            "money": None
            if ceiling.money is None
            else ceiling.money - self.money_spent - self.reserved_money,
        }

    def reserve(self) -> tuple[int, float]:
        """Reserve a whole attempt before dispatch; concurrent workers share this guard."""
        self.check_ceiling()
        tokens = self.manifest.context.max_tokens_per_query
        money = self._attempt_money(tokens)
        ceiling = self.manifest.ceiling
        if ceiling.provider_tokens is not None:
            if self.tokens + self.reserved_tokens + tokens > ceiling.provider_tokens:
                self.reason = "provider token ceiling cannot cover another attempt"
        if ceiling.money is not None:
            if self.money_spent + self.reserved_money + money > ceiling.money:
                self.reason = "money ceiling cannot cover another attempt"
        if self.reason:
            raise AbortRun(self.reason)
        self.reserved_tokens += tokens
        self.reserved_money += money
        return tokens, money

    def release(self, reservation: tuple[int, float]) -> None:
        self.reserved_tokens -= reservation[0]
        self.reserved_money -= reservation[1]

    def _attempt_money(self, tokens: int) -> float:
        prices = self.manifest.prices
        rate = max(
            (
                max(p.prompt_per_million, p.completion_per_million, p.embedding_per_million or 0)
                for p in prices
            ),
            default=0.0,
        )
        rerank = max((p.rerank_per_call or 0 for p in prices), default=0.0)
        return tokens * rate / 1_000_000 + rerank * self.manifest.context.max_llm_calls_per_query
