"""Query application service — wires stores + agent loop for the API."""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agentic_graphrag.agent.executor import Executor
from agentic_graphrag.app.contracts import QueryRequest, QueryResultData
from agentic_graphrag.app.conversion_store import ConversionStore
from agentic_graphrag.app.query_entry import run_query_entry
from agentic_graphrag.app.query_run import (
    stream_query_events as _stream_query_events,
)
from agentic_graphrag.app.wiring import (
    _chain_to_data,
    _entities_from_triples,
    _load_triples,
    build_executor_for_service,
    build_llm_for_service,
)
from agentic_graphrag.bootstrap.profile import RuntimeProfile
from agentic_graphrag.config import (
    AppConfig,
    Settings,
    get_config,
    get_settings,
)
from agentic_graphrag.core.events import EventBus
from agentic_graphrag.core.knowledge import KnowledgeBase
from agentic_graphrag.core.knowledge_versions import KnowledgeSnapshot
from agentic_graphrag.core.ports.entities import EntitySemanticIndex
from agentic_graphrag.core.ports.knowledge import KnowledgeStore
from agentic_graphrag.core.ports.llm import LLMClient
from agentic_graphrag.core.reasoning import ReasoningChain
from agentic_graphrag.governance.audit_store import AuditStore
from agentic_graphrag.governance.budget import BudgetTracker
from agentic_graphrag.governance.budget_policy import MultiLevelBudget
from agentic_graphrag.governance.source_store import SourceStore
from agentic_graphrag.knowledge.ingest_tasks import IngestTaskStore
from agentic_graphrag.knowledge.review.executor import ReviewExecutor
from agentic_graphrag.knowledge.review.queue import ReviewQueue
from agentic_graphrag.llm.http_transport import ProviderHttpPool
from agentic_graphrag.llm.provider import MockLLMProvider
from agentic_graphrag.retrieval.cache import RetrievalCache
from agentic_graphrag.stores.factory import (
    StoreBundle,
    create_live_bundle,
    create_offline_bundle,
)

# Re-exports for tests / public helpers
__all__ = [
    "QueryService",
    "build_default_service",
    "_chain_to_data",
    "_entities_from_triples",
    "_load_triples",
]

logger = logging.getLogger(__name__)


@dataclass
class QueryService:
    """Stateful query runner (holds StoreBundle for process lifetime)."""

    cfg: AppConfig
    settings: Settings
    bundle: StoreBundle
    allow_llm: bool = False
    known_entities: list[str] = field(default_factory=list)
    enable_triage: bool = True
    enable_cache: bool = True
    audit_store: AuditStore | None = None
    source_archive: SourceStore | None = None
    review_queue: ReviewQueue | None = None
    retrieval_cache: RetrievalCache | None = None
    multi_budget: MultiLevelBudget | None = None
    ingest_tasks: IngestTaskStore | None = None
    # BL-03: applies review decisions to the graph (set by ``attach_write_path``).
    review_executor: ReviewExecutor | None = None
    # Runtime profile name (offline | live | hybrid | eval) when built via bootstrap.
    profile: str = "offline"
    events: EventBus | None = None
    conversions: ConversionStore | None = None
    _read_side_subscribed: bool = False
    knowledge_store: KnowledgeStore | None = None
    entity_index: EntitySemanticIndex | None = None
    knowledge_base: KnowledgeBase | None = None
    snapshot: KnowledgeSnapshot | None = None
    parent: QueryService | None = field(default=None, repr=False)
    llm_http_pool: ProviderHttpPool = field(default_factory=ProviderHttpPool, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    @classmethod
    def create_offline(
        cls,
        *,
        seed_triples: str | Path = "data/processed/seed_triples.jsonl",
        cfg: AppConfig | None = None,
        settings: Settings | None = None,
    ) -> QueryService:
        """Offline default for CI / local: memory graph + seed triples + Mock LLM."""
        cfg = cfg or get_config()
        settings = settings or get_settings()
        bundle = create_offline_bundle(cfg=cfg, settings=settings)
        return cls._from_bundle(
            bundle, cfg=cfg, settings=settings, seed_triples=seed_triples, allow_llm=False
        )

    @classmethod
    def create_live(
        cls,
        *,
        seed_triples: str | Path = "data/processed/seed_triples.jsonl",
        cfg: AppConfig | None = None,
        settings: Settings | None = None,
        allow_memory_graph_fallback: bool = False,
        load_seed: bool = False,
    ) -> QueryService:
        """Live Neo4j + Qdrant backends (opt-in via ``AGR_USE_LIVE_STORES=1``)."""
        cfg = cfg or get_config()
        settings = settings or get_settings()
        bundle = create_live_bundle(
            cfg=cfg,
            settings=settings,
            allow_memory_graph_fallback=allow_memory_graph_fallback,
        )
        return cls._from_bundle(
            bundle,
            cfg=cfg,
            settings=settings,
            seed_triples=seed_triples,
            allow_llm=False,
            load_seed=load_seed,
        )

    @classmethod
    def create_for_profile(
        cls,
        rp: RuntimeProfile,
        *,
        seed_triples: str | Path = "data/processed/seed_triples.jsonl",
        cfg: AppConfig | None = None,
        settings: Settings | None = None,
    ) -> QueryService:
        """Wire a service for a resolved :class:`~agentic_graphrag.bootstrap.RuntimeProfile`."""
        from agentic_graphrag.bootstrap import build_stores

        cfg = cfg or get_config()
        settings = settings or get_settings()
        bundle = build_stores(rp, cfg=cfg, settings=settings)
        svc = cls._from_bundle(
            bundle,
            cfg=cfg,
            settings=settings,
            seed_triples=seed_triples,
            allow_llm=rp.allow_llm,
            load_seed=rp.caps.load_seed_graph,
        )
        svc.enable_cache = rp.caps.answer_cache
        svc.profile = rp.profile.value
        return svc

    @classmethod
    def _from_bundle(
        cls,
        bundle: StoreBundle,
        *,
        cfg: AppConfig,
        settings: Settings,
        seed_triples: str | Path,
        allow_llm: bool,
        load_seed: bool = True,
    ) -> QueryService:
        from agentic_graphrag.app.service_factory import service_from_bundle

        return service_from_bundle(
            cls,
            bundle,
            cfg=cfg,
            settings=settings,
            seed_triples=seed_triples,
            allow_llm=allow_llm,
            load_seed=load_seed,
        )

    def close(self) -> None:
        if self.parent is None:
            self.llm_http_pool.close()
        self.bundle.close()
        if self.knowledge_store is not None and self.parent is None:
            self.knowledge_store.close()
        if self.entity_index is not None and self.parent is None:
            self.entity_index.close()

    def run_query(
        self,
        req: QueryRequest,
        *,
        tenant_id: str = "default",
        user_id: str = "anonymous",
        idempotency_key: str | None = None,
    ) -> QueryResultData:
        from agentic_graphrag.app.knowledge_scope import prepare_query_service

        svc = prepare_query_service(self, req, tenant_id=tenant_id)
        return run_query_entry(
            svc, req, tenant_id=tenant_id, user_id=user_id, idempotency_key=idempotency_key
        )

    def run_query_chain(
        self,
        req: QueryRequest,
        *,
        tenant_id: str = "default",
        user_id: str = "anonymous",
    ) -> ReasoningChain:
        """Same production path as :meth:`run_query`, returning the full chain."""
        from agentic_graphrag.app.knowledge_scope import prepare_query_service
        from agentic_graphrag.app.query_run import execute_query_chain

        svc = prepare_query_service(self, req, tenant_id=tenant_id)
        return execute_query_chain(svc, req, tenant_id=tenant_id, user_id=user_id)

    def stream_query_events(
        self,
        req: QueryRequest,
        *,
        tenant_id: str = "default",
        user_id: str = "anonymous",
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        """Yield SSE (event, payload) pairs for progressive UI (P3-PERF-06)."""
        from agentic_graphrag.app.knowledge_scope import prepare_query_service

        svc = prepare_query_service(self, req, tenant_id=tenant_id)
        return _stream_query_events(svc, req, tenant_id=tenant_id, user_id=user_id)

    def submit_feedback(
        self,
        query_id: str,
        *,
        accurate: bool,
        reason: str = "",
        user_id: str = "",
        tenant_id: str = "default",
    ) -> dict[str, Any]:
        """FR-OP-03: feedback linked to reasoning chain → badcase/review queue."""
        from agentic_graphrag.app.feedback import submit_feedback

        return submit_feedback(
            self, query_id, accurate=accurate, reason=reason, user_id=user_id, tenant_id=tenant_id
        )

    def _build_executor(self) -> Executor:
        return build_executor_for_service(
            bundle=self.bundle,
            cfg=self.cfg,
            settings=self.settings,
            allow_llm=self.allow_llm,
            known_entities=self.known_entities,
            retrieval_cache=self.retrieval_cache,
            enable_cache=self.enable_cache,
        )

    def _build_llm(self, budget: BudgetTracker) -> LLMClient | MockLLMProvider:
        return build_llm_for_service(
            allow_llm=self.allow_llm,
            settings=self.settings,
            cfg=self.cfg,
            budget=budget,
            tenant_id=self.knowledge_base.tenant_id if self.knowledge_base else "default",
            kb_id=self.knowledge_base.kb_id if self.knowledge_base else "default",
        )


def build_default_service() -> QueryService:
    """Factory used by FastAPI lifespan, driven by the runtime profile.

    ``AGR_PROFILE`` picks one of ``offline`` (default), ``live``, ``hybrid`` or
    ``eval``; legacy ``AGR_USE_LIVE_STORES=1`` maps to ``live``. ``AGR_ALLOW_LLM=1``
    enables the real LLM when the profile allows it and ``LLM_API_KEY`` is set.
    Invalid combinations or unreachable stores fail at startup.
    """
    from agentic_graphrag.bootstrap import resolve_runtime_profile

    settings = get_settings()
    cfg = get_config()
    rp = resolve_runtime_profile(
        llm_api_key=settings.llm_api_key,
        llm_auth_required=settings.llm_auth_required,
        model_roles_configured=bool(cfg.models.roles),
    )
    return QueryService.create_for_profile(rp, cfg=cfg, settings=settings)
