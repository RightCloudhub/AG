"""Retrieval / answer caches with index-version invalidation (P3-PERF-04).

| Cache              | Key                                      | Invalidation              |
|--------------------|------------------------------------------|---------------------------|
| embedding          | text hash                                | content-addressed (none)  |
| sub-query retrieval| norm(query) + index_version              | bump index_version        |
| hot answers        | tenant+user+params+question+version      | bump + optional TTL       |
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agentic_graphrag.core.evidence import Candidate
from agentic_graphrag.core.versioning import IndexVersion
from agentic_graphrag.retrieval.memory_cache import CacheEntry as CacheEntry
from agentic_graphrag.retrieval.memory_cache import MemoryCache as MemoryCache

_DEFAULT_TENANT = "default"
_DEFAULT_USER = "anonymous"


def normalize_query_key(text: str) -> str:
    return " ".join((text or "").lower().split())


def content_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


class RetrievalCache:
    """Sub-query retrieval + answer cache keyed by index version + tenant scope."""

    def __init__(
        self,
        *,
        index_version: IndexVersion | None = None,
        answer_ttl_seconds: float = 3600.0,
        cache_dir: Path | str | None = None,
    ) -> None:
        self.index_version = index_version or IndexVersion()
        self.answer_ttl_seconds = answer_ttl_seconds
        self.retrieval = MemoryCache()
        self.answers = MemoryCache()
        self.embeddings = MemoryCache(max_entries=50_000)
        self.cache_dir = Path(cache_dir) if cache_dir else None
        # Shared per-tenant index generation (plan C-04): process-local IndexVersion
        # alone cannot invalidate entries after another process mutates the index.
        self.tenant_generation: Callable[[str], int] | None = None

    def _generation(self, tenant_id: str | None) -> int:
        if self.tenant_generation is None:
            return 0
        return self.tenant_generation(tenant_id or _DEFAULT_TENANT)

    def index_token(self, tenant_id: str | None = None) -> str:
        return f"{self.index_version.current()}:{self._generation(tenant_id)}"

    def retrieval_key(
        self,
        query: str,
        tools: str = "",
        *,
        tenant_id: str | None = None,
        index_token: str | None = None,
    ) -> str:
        """Tenant-scoped key — a tenant-scoped run must never read another's hits.

        Before ENT-06 hardening the key omitted the tenant and isolation relied
        on tenant-scoped runs *bypassing* the cache, which silently disabled
        P3-PERF-04 for every authenticated query. Scoping the key restores the
        cache and makes isolation structural (BL-04).
        """
        v = index_token if index_token is not None else self.index_token(tenant_id)
        scope = json.dumps([tenant_id, normalize_query_key(query), tools])
        return f"ret:v{v}:{content_hash(scope)}"

    def answer_key(
        self,
        question: str,
        *,
        tenant_id: str = _DEFAULT_TENANT,
        user_id: str = _DEFAULT_USER,
        max_hops: int | None = None,
        force_agentic: bool = False,
        timeout_ms: int | None = None,
        policy: str = "",
        index_token: str | None = None,
    ) -> str:
        """Tenant/user/params scoped key — never share answers across tenants."""
        v = index_token if index_token is not None else self.index_token(tenant_id)
        scope = json.dumps(
            [
                tenant_id,
                user_id,
                max_hops,
                force_agentic,
                timeout_ms,
                normalize_query_key(question),
                policy,
            ]
        )
        return f"ans:v{v}:{content_hash(scope)}"

    def embedding_key(self, text: str) -> str:
        return f"emb:{content_hash(text)}"

    def get_retrieval(
        self,
        query: str,
        tools: str = "",
        *,
        tenant_id: str | None = None,
        index_token: str | None = None,
    ) -> list[Candidate] | None:
        raw = self.retrieval.get(
            self.retrieval_key(
                query,
                tools,
                tenant_id=tenant_id,
                index_token=index_token,
            )
        )
        if raw is None:
            return None
        return [Candidate.model_validate(c) for c in raw]

    def set_retrieval(
        self,
        query: str,
        candidates: list[Candidate],
        tools: str = "",
        *,
        tenant_id: str | None = None,
        index_token: str | None = None,
    ) -> None:
        payload = [c.model_dump(mode="json") for c in candidates]
        self.retrieval.set(
            self.retrieval_key(
                query,
                tools,
                tenant_id=tenant_id,
                index_token=index_token,
            ),
            payload,
        )

    def get_answer(
        self,
        question: str,
        *,
        tenant_id: str = _DEFAULT_TENANT,
        user_id: str = _DEFAULT_USER,
        max_hops: int | None = None,
        force_agentic: bool = False,
        timeout_ms: int | None = None,
        policy: str = "",
        index_token: str | None = None,
    ) -> dict[str, Any] | None:
        return self.answers.get(
            self.answer_key(
                question,
                tenant_id=tenant_id,
                user_id=user_id,
                max_hops=max_hops,
                force_agentic=force_agentic,
                timeout_ms=timeout_ms,
                policy=policy,
                index_token=index_token,
            )
        )

    def set_answer(
        self,
        question: str,
        chain_payload: dict[str, Any],
        *,
        tenant_id: str = _DEFAULT_TENANT,
        user_id: str = _DEFAULT_USER,
        max_hops: int | None = None,
        force_agentic: bool = False,
        timeout_ms: int | None = None,
        policy: str = "",
        index_token: str | None = None,
    ) -> None:
        self.answers.set(
            self.answer_key(
                question,
                tenant_id=tenant_id,
                user_id=user_id,
                max_hops=max_hops,
                force_agentic=force_agentic,
                timeout_ms=timeout_ms,
                policy=policy,
                index_token=index_token,
            ),
            chain_payload,
            ttl_seconds=self.answer_ttl_seconds,
        )

    def get_embedding(self, text: str) -> list[float] | None:
        val = self.embeddings.get(self.embedding_key(text))
        return list(val) if isinstance(val, list) else None

    def set_embedding(self, text: str, vector: list[float]) -> None:
        self.embeddings.set(self.embedding_key(text), list(vector))

    def on_index_update(self) -> int:
        """Bump version so retrieval/answer keys naturally miss."""
        v = self.index_version.bump()
        self.retrieval.clear()
        self.answers.clear()
        return v

    def persist_cache_stats(self) -> None:
        """Write hit/miss/size counters for ops inspection.

        Renamed from ``persist_embeddings``: it never wrote embedding vectors,
        only these counters, and had no read-back path (BL-11).
        """
        if not self.cache_dir:
            return
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path = self.cache_dir / "cache_stats.json"
        stats = {
            "embeddings": self.embeddings.stats(),
            "retrieval": self.retrieval.stats(),
            "answers": self.answers.stats(),
            "index_version": self.index_version.current(),
        }
        path.write_text(json.dumps(stats), encoding="utf-8")
