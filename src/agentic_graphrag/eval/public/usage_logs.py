"""Read completed and outstanding provider charges from an attempt's durable log."""

from pathlib import Path
from typing import Any

from agentic_graphrag.eval.public.accounting import UNKNOWN_USAGE, UsageLedger, ledger_from_calls
from agentic_graphrag.eval.public.records import iter_jsonl


def read_usage(path: Path, *, elapsed_ms: float | None = None) -> UsageLedger:
    if not path.exists():
        return UNKNOWN_USAGE.model_copy(update={"elapsed_ms": elapsed_ms})
    calls: dict[int, dict[str, Any]] = {}
    for row in iter_jsonl(path):
        index = int(row.pop("call"))
        event = row.pop("event")
        if event not in {"dispatch", "completion"}:
            raise ValueError("unknown provider usage event")
        calls[index] = row
    return ledger_from_calls(calls.values(), elapsed_ms=elapsed_ms)
