#!/usr/bin/env python3
"""Socket-level tier load run over HTTP (plan L-11).

Measures from request submission to the first SSE frame and to completion, at a
declared concurrency, and writes the frozen manifest with the report. A latency
target is only evaluated with --live against a cold server; other runs report
`not_executed`.

  python scripts/tier_load.py --target http://127.0.0.1:8000 \
      --cases evals/datasets/routing_dev.jsonl --requests 100 --concurrency 4 \
      --corpus pilot --hardware "dev box" --provider-model gpt-4.1 --live
"""

from __future__ import annotations

import argparse
import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx

from agentic_graphrag.eval.load_report import (
    LoadManifest,
    LoadSample,
    load_report,
    parse_sse_events,
    sample_from_answer,
)

MS_PER_SECOND = 1000


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * MS_PER_SECOND)


def _failed(mode: str, transport: str, started: float, outcome: str) -> LoadSample:
    return LoadSample(mode, transport, _elapsed_ms(started), outcome=outcome)


def _stream_one(client: httpx.Client, question: str, mode: str) -> LoadSample:
    started = time.perf_counter()
    first_ms: int | None = None
    lines: list[str] = []
    body = {"question": question, "mode": mode}
    with client.stream("POST", "/v1/query/stream", json=body) as response:
        if response.status_code != 200:
            return _failed(mode, "sse", started, f"http_{response.status_code}")
        for line in response.iter_lines():
            if first_ms is None and line in {"event: thinking", "event: triage"}:
                first_ms = _elapsed_ms(started)
            lines.append(line)
    total_ms = _elapsed_ms(started)
    events = dict(parse_sse_events([*lines, ""]))
    if "answer" not in events:
        return LoadSample(mode, "sse", total_ms, first_ms, outcome="error")
    answer = json.loads(events["answer"])
    return sample_from_answer(answer, mode=mode, transport="sse", timing=(total_ms, first_ms))


def _json_one(client: httpx.Client, question: str, mode: str) -> LoadSample:
    started = time.perf_counter()
    response = client.post("/v1/query", json={"question": question, "mode": mode})
    if response.status_code != 200:
        return _failed(mode, "json", started, f"http_{response.status_code}")
    answer = response.json()["data"]
    return sample_from_answer(
        answer, mode=mode, transport="json", timing=(_elapsed_ms(started), None)
    )


def _run_one(args: argparse.Namespace, job: tuple[int, dict[str, Any]]) -> LoadSample:
    index, row = job
    mode = "deep" if row.get("label") == "multi_hop" else "fast"
    question = row["question"]
    headers = {"X-API-Key": args.api_key} if args.api_key else {}
    run = _stream_one if index % 2 == 0 else _json_one
    started = time.perf_counter()
    try:
        with httpx.Client(base_url=args.target, timeout=args.timeout, headers=headers) as client:
            return run(client, question, mode)
    except httpx.HTTPError as exc:
        return _failed(mode, "sse" if index % 2 == 0 else "json", started, type(exc).__name__)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True)
    parser.add_argument("--cases", type=Path, default=Path("evals/datasets/routing_dev.jsonl"))
    parser.add_argument("--requests", type=int, default=100)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--timeout", type=float, default=90.0)
    parser.add_argument("--api-key", default="")
    parser.add_argument("--corpus", default="")
    parser.add_argument("--hardware", default="")
    parser.add_argument("--provider-model", default="")
    parser.add_argument("--benchmark-manifest-sha256", default="")
    parser.add_argument("--warm", action="store_true", help="Reuse questions (cache-warm run)")
    parser.add_argument("--live", action="store_true", help="Evaluate targets (live LLM + stores)")
    parser.add_argument("--out", type=Path, default=Path("reports/tier_load.json"))
    args = parser.parse_args()
    rows = [json.loads(line) for line in args.cases.read_text("utf-8").splitlines() if line]
    rows = list({row["question"]: row for row in rows}.values())
    if not rows or args.requests < 1 or args.concurrency < 1:
        parser.error("nonempty cases and positive requests/concurrency are required")
    if not args.warm and args.requests > len(rows):
        parser.error(
            "cold runs require unique unchanged questions; reduce requests or supply more labels"
        )
    jobs = [(index, rows[index % len(rows)]) for index in range(args.requests)]
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        samples = list(pool.map(lambda job: _run_one(args, job), jobs))
    manifest = LoadManifest(
        target=args.target,
        concurrency=args.concurrency,
        requests=args.requests,
        corpus=args.corpus,
        hardware=args.hardware,
        provider_model=args.provider_model,
        cache_state="warm" if args.warm else "cold",
        live=args.live,
        extra={
            "benchmark_manifest_sha256": args.benchmark_manifest_sha256,
            "routing_set_sha256": hashlib.sha256(args.cases.read_bytes()).hexdigest(),
        },
    )
    report = load_report(manifest, samples)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report["targets"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
