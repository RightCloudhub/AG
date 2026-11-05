"""Live load and human false-resolution review required beyond metric-only checks."""

from __future__ import annotations

import json
from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from agentic_graphrag.config import resolve_path
from agentic_graphrag.eval.public.corpus import IntegrityError, file_sha256
from agentic_graphrag.eval.public.manifest import RunManifest, manifest_hash


class ArtifactRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class PromotionEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    manifest_sha256: str
    load_report: ArtifactRef
    false_resolution_review: ArtifactRef


class FalseResolutionReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    manifest_sha256: str
    reviewed_by: str = Field(min_length=1)
    reviewed_on: date
    reviewed_queries: int = Field(ge=1)
    flagged_cases: int = Field(ge=0)
    reviewed_flagged_cases: int = Field(ge=0)
    false_resolutions: int = Field(ge=0)
    unresolved_false_resolutions: int = Field(ge=0)
    notes: str = Field(min_length=1)


def _read(reference: ArtifactRef) -> dict[str, Any]:
    path = resolve_path(reference.path)
    if file_sha256(path) != reference.sha256:
        raise IntegrityError("promotion evidence artifact differs from its declared checksum")
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise IntegrityError("promotion evidence must be a JSON object")
    return value


def evidence_blockers(manifest: RunManifest, evidence: PromotionEvidence | None) -> list[str]:
    if evidence is None:
        return ["live load and human false-resolution review evidence are Pending"]
    if evidence.manifest_sha256 != manifest_hash(manifest):
        return ["promotion evidence belongs to another benchmark manifest"]
    load = _read(evidence.load_report)
    review = FalseResolutionReview.model_validate(_read(evidence.false_resolution_review))
    return _load_blockers(manifest, load) + _review_blockers(manifest, review)


def _load_blockers(manifest: RunManifest, report: dict[str, Any]) -> list[str]:
    source = report.get("manifest", {})
    problems = []
    if source.get("extra", {}).get("benchmark_manifest_sha256") != manifest_hash(manifest):
        problems.append("load evidence does not identify this benchmark configuration")
    if not source.get("live") or source.get("cache_state") != "cold" or report.get("cache_hits"):
        problems.append("a live run with cold query caches is required")
    if not all(source.get(k) for k in ("corpus", "hardware", "provider_model", "concurrency")):
        problems.append("load manifest lacks corpus/hardware/provider/concurrency")
    if not report.get("sample_count") or report["sample_count"] != source.get("requests"):
        problems.append("load observations are incomplete")
    if report.get("failure_count", 1):
        problems.append("load failures require resolution before promotion")
    return problems + _load_progress(manifest, report) + _load_tiers(manifest, report)


def _load_progress(manifest: RunManifest, report: dict[str, Any]) -> list[str]:
    problems = []
    first = report.get("deep_first_progress", {})
    if not first.get("count") or first.get("missing") or first.get("max_ms") is None:
        problems.append("deep SSE first-progress observations are incomplete")
    elif first["max_ms"] >= (manifest.promotion.max_first_progress_ms or 0):
        problems.append("deep first-progress bound failed")
    return problems


def _load_tiers(manifest: RunManifest, report: dict[str, Any]) -> list[str]:
    problems = []
    engines = report.get("by_engine", {})
    if not engines.get("requirement_register", {}).get("count"):
        problems.append("load did not observe the requirement-register engine")
    deep = report.get("by_tier", {}).get("deep", {}).get("p95_ms")
    if deep is None or deep > (manifest.promotion.max_deep_p95_ms or 0):
        problems.append("live deep P95 bound is missing or failed")
    return problems


def _review_blockers(manifest: RunManifest, review: FalseResolutionReview) -> list[str]:
    problems = []
    if review.manifest_sha256 != manifest_hash(manifest):
        problems.append("false-resolution review belongs to another manifest")
    if review.reviewed_flagged_cases != review.flagged_cases or review.unresolved_false_resolutions:
        problems.append("false-resolution review has unresolved cases")
    if review.false_resolutions > review.reviewed_queries:
        problems.append("invalid false-resolution review counts")
    rate = review.false_resolutions / review.reviewed_queries
    if rate > (manifest.promotion.max_false_resolution_rate or 0):
        problems.append("reviewed false-resolution bound failed")
    return problems
