#!/usr/bin/env python3
"""Route a labeled set through the production pipeline and report §3.3 metrics.

Offline this measures routing decisions only: correctness stays unmeasured, so
incorrect-release and harmful-misrouting need a live run with reviewed labels.

  PYTHONPATH=src python scripts/eval_routing.py evals/datasets/routing_dev.jsonl
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

from agentic_graphrag.app.contracts import QueryRequest
from agentic_graphrag.app.query_service import QueryService
from agentic_graphrag.eval.routing_eval import case_from_chain, load_routing_set, routing_report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path)
    parser.add_argument("--seed-triples", default="data/processed/pilot_triples.jsonl")
    parser.add_argument("--mode", choices=["auto", "fast"], default="fast")
    parser.add_argument("--out", type=Path, default=Path("reports/routing_eval.json"))
    args = parser.parse_args()
    svc = QueryService.create_offline(seed_triples=args.seed_triples)
    svc.enable_cache = False
    cases = []
    rows = load_routing_set(args.cases)
    for row in rows:
        req = QueryRequest(question=row["question"], mode=args.mode)
        chain = svc.run_query_chain(req, tenant_id="", user_id="routing-eval")
        cases.append(case_from_chain(row, chain.metadata.get("execution") or {}))
    svc.close()
    report = routing_report(cases)
    report["measurement"] = "offline routing against supplied labels; answer correctness unmeasured"
    report["dataset"] = {
        "path": str(args.cases),
        "sha256": hashlib.sha256(args.cases.read_bytes()).hexdigest(),
        "annotation_status": dict(Counter(row.get("annotation_status", "unknown") for row in rows)),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
