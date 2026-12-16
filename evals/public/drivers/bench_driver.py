#!/usr/bin/env python3
"""External-baseline driver for the public benchmark runner (protocol agr-bench-jsonl/1).

Runs INSIDE an isolated, locked environment (``evals/public/envs/<system>/.venv``) and
talks to ``agentic_graphrag.eval.public.adapter_external`` over stdin/stdout, one JSON
object per line. Standard library only, so it never needs the AgenticGraphRAG package.

Backends use source-reviewed, pinned APIs; public/live smoke acceptance remains
Not Executed. stdout is reserved for the protocol, including third-party C logs.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

PROTOCOL = "agr-bench-jsonl/1"
_TOKEN = re.compile(r"\w+")


def _tokens(text: str) -> set[str]:
    return {t.lower() for t in _TOKEN.findall(text)}


def _load_corpus(path: str) -> list[dict[str, str]]:
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
    return rows


class StubBackend:
    """Offline stand-in: ranks passages by token overlap; answers with the top title."""

    name = "stub"
    version = "stub-1"

    def __init__(self) -> None:
        self.passages: list[dict[str, str]] = []
        self.config: dict[str, Any] = {}

    def prepare(self, req: dict[str, Any]) -> dict[str, Any]:
        from native_common import check_index, index_identity

        marker = check_index(req)
        self.passages = _load_corpus(req["corpus_path"])
        self.config = dict(req.get("config") or {})
        if not req.get("load_only"):
            marker.write_text(json.dumps(index_identity(req)), encoding="utf-8")
        usage = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "embed_tokens": 0,
            "llm_calls": 0,
            "embed_calls": 0,
            "rerank_calls": 0,
            "charges": [],
        }
        return {"passages": len(self.passages), "usage": usage}

    def answer(self, req: dict[str, Any]) -> dict[str, Any]:
        qid = req["question_id"]
        if qid in self.config.get("fail_question_ids", []):
            raise RuntimeError("429 Too Many Requests (stub)")
        if qid in self.config.get("sleep_question_ids", []):
            time.sleep(float(self.config.get("sleep_seconds", 5)))
        q = _tokens(req["question"])
        ranked = sorted(
            self.passages,
            key=lambda p: (-len(q & _tokens(p["title"] + " " + p["text"])), p["passage_id"]),
        )[: int(req.get("top_k", 5))]
        top = ranked[0]["title"] if ranked else "cannot answer"
        retrieved = [{"passage_id": p["passage_id"]} for p in ranked]
        context = [{"text": p["text"]} for p in ranked]  # text-only, like native contexts
        usage = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "llm_calls": 0,
            "embed_tokens": 0,
            "embed_calls": 0,
            "rerank_calls": 0,
            "charges": [],
        }
        return {
            "prediction": f"Answer: {top}",
            "retrieved": retrieved,
            "context": context,
            "usage": usage,
            "score": None,
            "seed_control": "not_supported",
        }


def backend_for(name):
    if name == "lightrag":
        from native_lightrag import LightRAGBackend

        return LightRAGBackend()
    if name == "hipporag2":
        from native_hipporag import HippoRAG2Backend

        return HippoRAG2Backend()
    return StubBackend()


def handle(backend: Any, req: dict[str, Any]) -> dict[str, Any]:
    op = req.get("op")
    if op == "hello":
        return {
            "protocol": PROTOCOL,
            "system": backend.name,
            "version": backend.version,
            "revision": getattr(backend, "revision", None),
        }
    if op == "prepare":
        Path(req["workdir"]).mkdir(parents=True, exist_ok=True)
        return backend.prepare(req)
    if op == "answer":
        return backend.answer(req)
    if op == "shutdown":
        if hasattr(backend, "close"):
            backend.close()
        return {}
    raise ValueError(f"unknown op {op!r}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--backend", choices=["stub", "lightrag", "hipporag2"], required=True)
    args = parser.parse_args(argv)
    import os

    protocol_out = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", buffering=1)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.stderr
    backend = backend_for(args.backend)
    for line in sys.stdin:
        if not line.strip():
            continue
        req = json.loads(line)
        try:
            reply = {"ok": True, **handle(backend, req)}
        except Exception as exc:  # noqa: BLE001 — reported to the runner, never swallowed
            reply = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        reply["request_id"] = req.get("request_id")
        protocol_out.write(json.dumps(reply, ensure_ascii=False) + "\n")
        protocol_out.flush()
        if req.get("op") == "shutdown":
            break
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
