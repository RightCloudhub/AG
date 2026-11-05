"""Synthetic acceptance-shape regressions, not measured public benchmark results."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from pydantic import ValidationError

from agentic_graphrag.eval.public.accounting import ledger_from_calls
from agentic_graphrag.eval.public.corpus import IntegrityError, file_sha256
from agentic_graphrag.eval.public.enums import StepDownLevel
from agentic_graphrag.eval.public.manifest import RunManifest, load_manifest, manifest_hash
from agentic_graphrag.eval.public.operator_report import template_report
from agentic_graphrag.eval.public.planning import declared_cells, plan_trials
from agentic_graphrag.eval.public.promotion_evidence import PromotionEvidence, evidence_blockers
from agentic_graphrag.eval.public.promotion_integrity import final_blockers

FINAL = Path(__file__).parents[2] / "configs/benchmarks/hipporag.yaml"


def _manifest():
    m = load_manifest(FINAL)
    return m.model_copy(
        update={
            "ceiling": m.ceiling.model_copy(
                update={
                    "provider_tokens": 1_000_000_000,
                    "money": 1_000_000,
                }
            )
        }
    )


def _report(m):
    report = template_report(m)
    report["status"] = "complete"
    for cell in report["cells"]:
        n = cell["planned"]
        cell.update(
            status="complete",
            n=n,
            evidence={key: {"mean": 0.5, "measured": n} for key in ("context", "retrieved_all")},
            cost={
                **{
                    key: {"mean": value, "coverage": 1}
                    for key, value in (
                        ("tokens_per_query", 100),
                        ("money_per_query", 0.001),
                        ("llm_calls_per_query", 1),
                    )
                },
                "latency_measured": n,
            },
        )
    n = sum(c["n"] for c in report["cells"])
    report["journal_validation"] = {
        "ok": True,
        "expected": n,
        "completed": n,
        "unknown_spend_trials": 0,
    }
    for index in report["index_costs"]:
        index.update(
            status="executed",
            money=0,
            construction_ms=1,
            shared_index=False,
            usage=ledger_from_calls([], elapsed_ms=1).model_dump(mode="json"),
        )
    return report


def test_final_requires_frozen_thousand_and_fixed_level_three_subset():
    raw = _manifest().model_dump(mode="json")
    for key, value in (("questions_per_dataset", 999), ("ceiling", {"reduced_questions": 499})):
        with pytest.raises(ValidationError, match="1000|500"):
            RunManifest.model_validate({**raw, key: value})
    m = _manifest()
    ids = {d.name: [str(i) for i in range(999)] for d in m.datasets}
    with pytest.raises(ValueError, match="1000"):
        plan_trials(m, ids)


@pytest.mark.parametrize("level,total", [(0, 54000), (1, 43200), (2, 30000), (3, 15000)])
def test_declared_cells_match_exact_planning_at_each_scale(level, total):
    m = _manifest()
    arms = tuple(
        a.model_copy(update={"stochastic": False}) if i < 2 else a for i, a in enumerate(m.arms)
    )
    m = m.model_copy(
        update={
            "arms": arms,
            "ceiling": m.ceiling.model_copy(update={"step_down_level": StepDownLevel(level)}),
        }
    )
    ids = {d.name: [str(i) for i in range(1000)] for d in m.datasets}
    keys = plan_trials(m, ids)
    counts = {}
    for key in keys:
        cell = (key.arm, key.dataset, key.run_seed)
        counts[cell] = counts.get(cell, 0) + 1
    assert counts == declared_cells(m)
    assert len(keys) == total
    assert final_blockers(m, _report(m)) == []


@pytest.mark.parametrize("problem", ["seed", "duplicate", "question", "journal", "recall", "money"])
def test_promotion_rejects_incomplete_or_duplicate_acceptance_cells(problem):
    m = _manifest()
    report = _report(m)
    if problem == "seed":
        report["cells"].pop()
    elif problem == "duplicate":
        report["cells"].append(deepcopy(report["cells"][0]))
    elif problem == "question":
        report["cells"][0]["n"] -= 1
    elif problem == "journal":
        report["journal_validation"]["completed"] -= 1
    elif problem == "recall":
        next(c for c in report["cells"] if c["arm"] == "ag_registry")["evidence"]["context"][
            "measured"
        ] = 1
    else:
        report["cells"][0]["cost"]["money_per_query"]["coverage"] = 0.9
    assert final_blockers(m, report)


def test_aggregate_ceiling_counts_all_queries_and_unique_index_spend():
    m = _manifest()
    m = m.model_copy(update={"ceiling": m.ceiling.model_copy(update={"money": 50})})
    assert any("aggregate ceiling" in e for e in final_blockers(m, _report(m)))


def test_missing_and_tampered_acceptance_artifacts_cannot_enable_promotion(tmp_path):
    m = _manifest()
    assert evidence_blockers(m, None)
    load = tmp_path / "load.json"
    review = tmp_path / "review.json"
    load.write_text("{}")
    review.write_text("{}")
    evidence = PromotionEvidence.model_validate(
        {
            "manifest_sha256": manifest_hash(m),
            "load_report": {"path": str(load), "sha256": file_sha256(load)},
            "false_resolution_review": {"path": str(review), "sha256": file_sha256(review)},
        }
    )
    load.write_text(json.dumps({"live": True}))
    with pytest.raises(IntegrityError, match="checksum"):
        evidence_blockers(m, evidence)
