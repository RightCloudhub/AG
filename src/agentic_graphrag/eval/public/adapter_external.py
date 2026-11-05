"""External baselines (LightRAG, HippoRAG 2) behind an isolated subprocess (B-05).

The external package runs in its own locked environment (``evals/public/envs/<system>``)
and speaks a line-delimited JSON protocol on stdin/stdout, so it never enters core or
offline imports. Each request has a deadline; a timed-out driver is killed and
restarted (its prepared index is reloaded, not rebuilt — ``load_only``).
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from agentic_graphrag.core.constants import MILLISECONDS_PER_SECOND
from agentic_graphrag.eval.public.accounting import ledger_from_payload
from agentic_graphrag.eval.public.adapters_base import AdapterResult, PrepareReport, error_result
from agentic_graphrag.eval.public.alignment import EvidenceRef, PassageResolver, align
from agentic_graphrag.eval.public.driver_io import LineReader
from agentic_graphrag.eval.public.enums import ArmName, TrialStatus
from agentic_graphrag.eval.public.operator_io import write_json
from agentic_graphrag.eval.public.records import Passage, QuestionInput
from agentic_graphrag.eval.public.usage_logs import read_usage

PROTOCOL = "agr-bench-jsonl/1"
HELLO_TIMEOUT_SECONDS = 30.0
SHUTDOWN_TIMEOUT_SECONDS = 5.0


class DriverError(RuntimeError):
    """The external driver answered ``ok: false`` or broke the protocol."""


class SubprocessAdapter:
    def __init__(
        self,
        arm: ArmName,
        command: list[str],
        *,
        workdir: Path,
        request_timeout: float,
        native_config: dict[str, Any] | None = None,
        top_k: int = 5,
        prepare_timeout: float | None = None,
        expected_revision: str | None = None,
        provider_env: dict[str, str] | None = None,
    ) -> None:
        self.arm = arm
        self.command = list(command)
        self.workdir = workdir
        self.request_timeout = request_timeout
        self.native_config = dict(native_config or {})
        self.top_k = top_k
        self.prepare_timeout = prepare_timeout or request_timeout
        self.expected_revision = expected_revision
        self.provider_env = dict(provider_env or {})
        self.proc: subprocess.Popen[bytes] | None = None
        self.reader = LineReader()
        self._lock = threading.RLock()
        self.resolver: PassageResolver | None = None
        self._prepare_request: dict[str, Any] | None = None
        self.info: dict[str, Any] = {}
        self.prepare_limits: dict[str, int | float | None] = {}

    # -- process management -------------------------------------------------
    def _start(self, *, timeout: float = HELLO_TIMEOUT_SECONDS) -> None:
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.reader = LineReader()
        with (self.workdir / "driver.stderr.log").open("ab") as stderr:
            self.proc = subprocess.Popen(
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=stderr,
                cwd=self.workdir,
                env={**os.environ, **self.provider_env, "PYTHON_DOTENV_DISABLED": "1"},
            )
        self.info = self._request({"op": "hello"}, min(timeout, HELLO_TIMEOUT_SECONDS))
        if self.info.get("protocol") != PROTOCOL:
            raise DriverError(f"driver protocol mismatch: {self.info.get('protocol')!r}")
        if self.expected_revision and self.info.get("revision") != self.expected_revision:
            self._kill()
            raise DriverError("installed external package differs from its pinned revision")

    def _ensure(self, *, timeout: float | None = None) -> None:
        seconds = self.prepare_timeout if timeout is None else timeout
        started = time.monotonic()
        if self.proc is None or self.proc.poll() is not None:
            self._start(timeout=seconds)
            if self._prepare_request is not None:
                reload = {**self._prepare_request, "load_only": True}
                self._request(reload, max(0.0, seconds - (time.monotonic() - started)))

    def _kill(self) -> None:
        if self.proc is not None:
            self.proc.kill()
            self.proc.wait()
            if self.proc.stdin is not None:
                self.proc.stdin.close()
            if self.proc.stdout is not None:
                self.proc.stdout.close()
            self.proc = None

    def _request(self, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        assert self.proc is not None and self.proc.stdin is not None
        request_id = str(uuid4())
        self.proc.stdin.write(
            (json.dumps({**payload, "request_id": request_id}, ensure_ascii=False) + "\n").encode()
        )
        self.proc.stdin.flush()
        assert self.proc.stdout is not None
        line = self.reader.read(self.proc.stdout, timeout)
        if line is None:
            self._kill()
            raise TimeoutError(f"external driver timed out after {timeout:.0f}s")
        if not line:
            self._kill()
            raise DriverError("external driver exited without a response")
        reply: dict[str, Any] = json.loads(line)
        if reply.get("request_id") != request_id:
            self._kill()
            raise DriverError("driver response ID does not match its request")
        if not reply.get("ok"):
            raise DriverError(str(reply.get("error") or "driver error"))
        return reply

    # -- adapter protocol ---------------------------------------------------
    def prepare(self, passages: list[Passage], corpus_sha256: str) -> PrepareReport:
        t0 = time.perf_counter()
        corpus = self.workdir / "corpus.jsonl"
        self.workdir.mkdir(parents=True, exist_ok=True)
        with corpus.open("w", encoding="utf-8") as fh:
            for p in passages:  # permitted corpus text only — no answers or labels
                row = {"passage_id": p.passage_id, "title": p.title, "text": p.text}
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        request: dict[str, Any] = {
            "op": "prepare",
            "corpus_path": str(corpus),
            "corpus_sha256": corpus_sha256,
            "workdir": str(self.workdir / "index"),
            "config": self.native_config,
            "native_query_cache": False,
            "usage_path": str(self.workdir / "index-usage.jsonl"),
            "limits": self.prepare_limits,
        }
        with self._lock:
            self._ensure()
            marker = self.workdir / "index" / "prepared.json"
            reply = self._request({**request, "load_only": marker.exists()}, self.prepare_timeout)
        self._prepare_request = request
        if int(reply.get("passages", -1)) != len(passages):
            raise DriverError(f"driver indexed {reply.get('passages')} of {len(passages)} passages")
        self.resolver = PassageResolver(passages)
        saved = self.workdir / "preparation.json"
        if saved.exists():
            report = PrepareReport.model_validate_json(saved.read_text())
            if report.passages != len(passages) or report.corpus_sha256 != corpus_sha256:
                raise DriverError("index accounting belongs to a different corpus")
            return report
        elapsed = (time.perf_counter() - t0) * MILLISECONDS_PER_SECOND
        usage = read_usage(Path(request["usage_path"]), elapsed_ms=elapsed)
        if reply.get("usage") is not None and usage.charges is None:
            usage = ledger_from_payload(reply["usage"], elapsed_ms=elapsed)
        report = PrepareReport(
            arm=self.arm,
            passages=len(passages),
            corpus_sha256=corpus_sha256,
            usage=usage.model_copy(update={"scope": "indexing"}),
            stats={"driver": self.info},
        )
        write_json(saved, report.model_dump(mode="json"))
        return report

    def answer(self, question: QuestionInput, *, run_seed: int) -> AdapterResult:
        t0 = time.perf_counter()
        usage_path = self.workdir / "usage" / f"{uuid4()}.jsonl"
        try:
            with self._lock:
                self._ensure(timeout=self.request_timeout)
                reply = self._request(
                    {
                        "op": "answer",
                        "question_id": question.question_id,
                        "question": question.question,
                        "run_seed": run_seed,
                        "top_k": self.top_k,
                        "usage_path": str(usage_path),
                    },
                    max(0.0, self.request_timeout - (time.perf_counter() - t0)),
                )
            return self._result(reply, t0)
        except Exception as exc:
            elapsed = (time.perf_counter() - t0) * MILLISECONDS_PER_SECOND
            return error_result(exc, elapsed_ms=elapsed, usage=read_usage(usage_path)).model_copy(
                update={"extra": {"usage_log": str(usage_path)}}
            )

    def _result(self, reply: dict[str, Any], t0: float) -> AdapterResult:
        if self.resolver is None:
            raise RuntimeError("prepare() must run before answer()")
        retrieved, r_report = align(self.resolver, _refs(reply.get("retrieved")))
        context, c_report = align(self.resolver, _refs(reply.get("context")))
        elapsed = (time.perf_counter() - t0) * MILLISECONDS_PER_SECOND
        score = reply.get("score")
        return AdapterResult(
            prediction=str(reply.get("prediction") or ""),
            status=TrialStatus.ANSWERED,
            confidence=None if score is None else float(score),
            retrieved_passage_ids=retrieved if reply.get("retrieved") is not None else None,
            context_passage_ids=context if reply.get("context") is not None else None,
            cited_passage_ids=None,
            alignment={"retrieved": r_report, "context": c_report},
            usage=ledger_from_payload(reply.get("usage"), elapsed_ms=elapsed),
            timings_ms={"total": elapsed},
            seed_control=str(reply.get("seed_control") or "not_supported"),
        )

    def close(self) -> None:
        if self.proc is None:
            return
        try:
            self._request({"op": "shutdown"}, SHUTDOWN_TIMEOUT_SECONDS)
        except (DriverError, TimeoutError, OSError):
            pass
        self._kill()


def _refs(items: Any) -> list[EvidenceRef]:
    refs: list[EvidenceRef] = []
    for item in items or []:
        if isinstance(item, dict):
            refs.append(
                EvidenceRef(
                    ref_id=str(item.get("passage_id") or ""), content=str(item.get("text") or "")
                )
            )
        else:
            refs.append(EvidenceRef(content=str(item)))
    return refs
