"""Tiered query policy configuration (plan C-05 / L-01…L-09).

Fast Answer is a preference: confidently single-hop questions run one hybrid
retrieval + rerank + single synthesis pass; anything uncertain runs Deep
Reasoning. The total wall-clock cap stays ``guardrails.query_timeout_seconds``.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class FastRerankMode(StrEnum):
    """Fast-tier reranker: the configured one, or lexical when none is configured."""

    CONFIGURED = "configured"
    LEXICAL = "lexical"
    NONE = "none"


class FastTierConfig(BaseModel):
    # Soft budget for the whole fast attempt (routing, retrieval, rerank, synthesis).
    # Exhausting it escalates to Deep with the remaining total time.
    soft_deadline_ms: int = Field(default=6000, ge=100)
    channel_top_k: int = Field(default=20, ge=1)
    context_top_k: int = Field(default=8, ge=1)
    rerank: FastRerankMode = FastRerankMode.CONFIGURED
    # Below this many fused hits the evidence is too weak to answer fast.
    min_evidence: int = Field(default=2, ge=1)


class RoutingConfig(BaseModel):
    # Rule hits below this confidence route to Deep when Fast Answer is preferred.
    min_fast_confidence: float = Field(default=0.85, ge=0.0, le=1.0)
    # Optional light LLM classifier for ambiguous questions; bounded by this timeout.
    classifier_enabled: bool = True
    classifier_timeout_ms: int = Field(default=800, ge=50)
    rules_version: str = "triage-rules-v2"


class ConversionConfig(BaseModel):
    """Convert-to-Deep idempotency records (plan L-09)."""

    idempotency_ttl_hours: float = Field(default=24.0, gt=0)
    store_file: str = "query_conversions.sqlite3"


class QueryTierConfig(BaseModel):
    policy_version: str = "tiers-v1"
    # Kept back from new work so a partial / no-answer result can still be released.
    finalize_reserve_ms: int = Field(default=1500, ge=0)
    # Documented SLO for the first SSE progress frame; measured by the load harness.
    first_progress_target_ms: int = Field(default=2000, ge=1)
    fast_p95_target_ms: int = Field(default=8000, ge=1)
    fast: FastTierConfig = Field(default_factory=FastTierConfig)
    routing: RoutingConfig = Field(default_factory=RoutingConfig)
    conversion: ConversionConfig = Field(default_factory=ConversionConfig)
