"""Metered OpenAI-compatible calls for isolated native algorithms; no replay cache."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

import httpx
from native_quota import admit


class Provider:
    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.models = config["models"]
        self.lock = threading.RLock()
        self.io_lock = threading.Lock()
        self.calls: list[dict[str, Any]] = []
        self.path: Path | None = None
        self.deadline = 0.0
        self.seed: int | None = None
        self.indexing = False

    def begin(self, request: dict[str, Any], *, indexing: bool = False) -> None:
        self.path = Path(request["usage_path"])
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            raise ValueError("usage ledger already exists; refusing an untracked billed retry")
        self.calls = []
        self.indexing = indexing
        self.limits = (
            request.get("limits", {})
            if indexing
            else {"tokens": self.config["max_tokens_per_query"]}
        )
        seconds = self.config["index_timeout_seconds" if indexing else "query_timeout_seconds"]
        self.deadline = time.monotonic() + seconds
        self.seed = request.get("run_seed")

    def _write(self, event: str, index: int) -> None:
        assert self.path is not None
        with self.path.open("a", encoding="utf-8") as file:
            file.write(json.dumps({"event": event, "call": index, **self.calls[index]}) + "\n")
            file.flush()
            os.fsync(file.fileno())

    def _admit(self, payload: dict[str, Any], kind: str) -> int:
        with self.lock:
            if self.deadline <= time.monotonic():
                raise TimeoutError("native provider deadline exhausted")
            admit(self.calls, payload, kind=kind, limits=self.limits, prices=self.config["prices"])
            if not self.indexing and len(self.calls) >= self.config["max_calls_per_query"]:
                raise RuntimeError("native provider call ceiling reached")
            self.calls.append(
                dict(
                    model_id=payload["model"],
                    kind=kind,
                    prompt_tokens=None,
                    completion_tokens=None,
                    tokens=None,
                    completed=False,
                )
            )
            index = len(self.calls) - 1
            self._write("dispatch", index)
            return index

    def _finish(self, index: int, data: dict[str, Any] | None) -> None:
        with self.lock:
            charge = self.calls[index]
            usage = (data or {}).get("usage") or {}
            charge["completed"] = data is not None
            if charge["kind"] == "chat":
                charge["prompt_tokens"] = usage.get("prompt_tokens")
                charge["completion_tokens"] = usage.get("completion_tokens")
                values = [charge["prompt_tokens"], charge["completion_tokens"]]
                if all(type(v) is int and v >= 0 for v in values):
                    charge["tokens"] = sum(values)
            else:
                charge["tokens"] = usage.get("total_tokens", usage.get("prompt_tokens"))
            self._write("completion", index)

    def _post(self, path: str, payload: dict[str, Any], *, kind: str) -> dict[str, Any]:
        with self.io_lock:
            return self._dispatch(path, payload, kind=kind)

    def _dispatch(self, path: str, payload: dict[str, Any], *, kind: str) -> dict[str, Any]:
        base = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")
        key = os.environ.get("LLM_API_KEY", "")
        if kind == "embedding":
            base = os.environ.get("LLM_EMBEDDING_BASE_URL") or base
            key = os.environ.get("LLM_EMBEDDING_API_KEY") or key
        if not key:
            raise RuntimeError("LLM_API_KEY is required for a native benchmark")
        index = self._admit(payload, kind)
        data = None
        try:
            with httpx.Client(timeout=max(0.001, self.deadline - time.monotonic())) as client:
                response = client.post(
                    base.rstrip("/") + path,
                    json=payload,
                    headers={"Authorization": "Bearer " + key},
                )
                response.raise_for_status()
                data = response.json()
            return data
        finally:
            self._finish(index, data)

    def chat(
        self, messages: list[dict[str, str]], *, role: str = "generator", **kwargs: Any
    ) -> dict:
        import tiktoken

        codec = tiktoken.get_encoding("cl100k_base")
        count = sum(len(codec.encode_ordinary(m["content"])) + 4 for m in messages) + 3
        if count > self.config["max_context_tokens"]:
            raise ValueError("benchmark input-context token limit exceeded")
        pin = self.models.get(role) or self.models["generator"]
        limit = kwargs.get("max_new_tokens", kwargs.get("max_tokens", 2048))
        payload = {
            "model": pin["id"],
            "messages": messages,
            "temperature": 0.0,
            "max_tokens": max(1, min(int(limit), self.config["max_context_tokens"] - count)),
        }
        if kwargs.get("response_format"):
            payload["response_format"] = kwargs["response_format"]
        if self.seed is not None and pin.get("supports_seed"):
            payload["seed"] = self.seed
        return self._post("/chat/completions", payload, kind="chat")

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        payload = {"model": self.models["embedding"]["id"], "input": texts}
        data = self._post("/embeddings", payload, kind="embedding")
        rows = sorted(data["data"], key=lambda row: row["index"])
        if [r["index"] for r in rows] != list(range(len(texts))):
            raise ValueError("embedding response has missing or duplicate indices")
        return [row["embedding"] for row in rows]

    def usage(self) -> dict[str, Any]:
        def total(kind: str, field: str) -> int | None:
            values = [c[field] for c in self.calls if c["kind"] == kind]
            return None if any(v is None for v in values) else sum(values)

        return {
            "charges": list(self.calls),
            "prompt_tokens": total("chat", "prompt_tokens"),
            "completion_tokens": total("chat", "completion_tokens"),
            "embed_tokens": total("embedding", "tokens"),
            "llm_calls": sum(c["kind"] == "chat" for c in self.calls),
            "embed_calls": sum(c["kind"] == "embedding" for c in self.calls),
            "rerank_calls": 0,
        }
