"""Immutable retrieval diagnostics snapshot (plan R-01/R-02).

Captured around the production channel dispatch → RRF → rerank sequence so the
retrieval tester, the fast tier and benchmark adapters all report the *same*
stages. Channel scores keep their own meaning; RRF scores are never relabeled as
rerank scores, and a missing rerank score stays ``None``.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from agentic_graphrag.core.evidence import Candidate

STATUS_OK = "ok"
STATUS_FAILED = "failed"
STATUS_UNAVAILABLE = "unavailable"
STATUS_SKIPPED = "skipped"
CHANNEL_VECTOR = "vector"
CHANNEL_FULLTEXT = "fulltext"
CHANNEL_GRAPH = "graph"
ALL_CHANNELS = (CHANNEL_VECTOR, CHANNEL_FULLTEXT, CHANNEL_GRAPH)


class ChannelRun(BaseModel):
    """One channel's raw ranked list before fusion."""

    model_config = ConfigDict(frozen=True)

    channel: str
    status: str = STATUS_OK
    error: str | None = None
    duration_ms: float = 0.0
    hits: list[Candidate] = Field(default_factory=list)


class RerankRun(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: str = "none"
    model: str | None = None
    applied: bool = False
    fallback: str | None = None
    duration_ms: float = 0.0


class RetrievalSnapshot(BaseModel):
    """Raw channel lists, fused (RRF) order and reranked order for one query."""

    model_config = ConfigDict(frozen=True)

    query: str
    channels: list[ChannelRun] = Field(default_factory=list)
    fused: list[Candidate] = Field(default_factory=list)
    reranked: list[Candidate] = Field(default_factory=list)
    final: list[Candidate] = Field(default_factory=list)
    rerank: RerankRun = Field(default_factory=RerankRun)
    rrf_k: int = 60
    config: dict[str, Any] = Field(default_factory=dict)
    index_version: int | None = None
    cache_state: str = "bypass"
    hidden_by_visibility: int = 0

    def channel(self, name: str) -> ChannelRun | None:
        return next((c for c in self.channels if c.channel == name), None)

    def unavailable_channels(self) -> list[str]:
        return [c.channel for c in self.channels if c.status in (STATUS_FAILED, STATUS_UNAVAILABLE)]
