"""Construct internal benchmark arms over one corpus-only, immutable prepared index."""

from __future__ import annotations

import dataclasses
from pathlib import Path

from agentic_graphrag.config import AppConfig, Settings, build_llm_provider, resolve_path
from agentic_graphrag.config_rerank import RerankConfig
from agentic_graphrag.core.deadline import QueryDeadline
from agentic_graphrag.core.enums import RerankKind
from agentic_graphrag.core.ports.llm import LLMClient
from agentic_graphrag.eval.public.accounting import ledger_from_calls
from agentic_graphrag.eval.public.adapter_ag import AGArmAdapter
from agentic_graphrag.eval.public.adapter_vector import VectorArmAdapter, VectorArmConfig
from agentic_graphrag.eval.public.adapters_base import AdapterResult, BenchAdapter
from agentic_graphrag.eval.public.alignment import PassageResolver
from agentic_graphrag.eval.public.composition import arm_config, build_ag_service, workspace_path
from agentic_graphrag.eval.public.context_limits import bounded_payload
from agentic_graphrag.eval.public.corpus import IntegrityError
from agentic_graphrag.eval.public.dataset_artifacts import FrozenDataset
from agentic_graphrag.eval.public.enums import ArmKind, RunKind, TrialStatus
from agentic_graphrag.eval.public.index_artifacts import load_index, save_index
from agentic_graphrag.eval.public.indexing import (
    Extractor,
    GateSpec,
    PreparedIndex,
    llm_extractor,
    load_bench_schema,
    prepare_ag_index,
)
from agentic_graphrag.eval.public.manifest import RunManifest, manifest_hash
from agentic_graphrag.eval.public.manifest_models import ArmSpec
from agentic_graphrag.eval.public.request_quota import RequestQuota, attach_quota
from agentic_graphrag.eval.public.spend_guard import SpendGuard
from agentic_graphrag.governance.budget import BudgetTracker
from agentic_graphrag.governance.provider_usage import UsageCapture, capture_usage
from agentic_graphrag.llm.provider import MockLLMProvider
from agentic_graphrag.retrieval.fusion import Reranker
from agentic_graphrag.retrieval.rerankers import build_reranker


def common_config(base: AppConfig, manifest: RunManifest) -> AppConfig:
    cfg = base.model_copy(deep=True)
    models, ctx = manifest.models, manifest.context
    cfg.llm.strong_model = models.generator.id
    cfg.llm.light_model = (models.verifier or models.generator).id
    cfg.llm.embedding_model = models.embedding.id
    cfg.llm.temperature = 0.0
    cfg.llm.timeout_seconds = ctx.query_timeout_seconds
    cfg.llm.embedding_api_key = ""
    cfg.llm.embedding_base_url = ""
    cfg.llm.resilience.fallback_to_light = False
    cfg.guardrails.requirement_register.verifier.model = cfg.llm.light_model
    cfg.guardrails.requirement_register.context_limit_tokens = ctx.max_context_tokens
    cfg.retrieval.top_k = ctx.top_k
    cfg.retrieval.vector_top_k = cfg.retrieval.fulltext_top_k = ctx.candidate_pool
    cfg.retrieval.rerank = rerank_config(manifest)
    return cfg


def rerank_config(manifest: RunManifest) -> RerankConfig:
    pin = manifest.models.reranker
    if manifest.run_kind is RunKind.FIXTURE or (pin and pin.provider == "lexical"):
        return RerankConfig(kind=RerankKind.LEXICAL, candidate_pool=manifest.context.candidate_pool)
    if pin is None:
        return RerankConfig(kind=RerankKind.NONE)
    if pin.provider != "http" or not manifest.rerank_endpoint:
        raise IntegrityError(
            "public reranker requires a pinned HTTP endpoint or declared lexical model"
        )
    return RerankConfig(
        kind=RerankKind.HTTP,
        endpoint=manifest.rerank_endpoint,
        model=pin.id,
        candidate_pool=manifest.context.candidate_pool,
    )


def client_for(
    cfg: AppConfig, settings: Settings, *, budget: BudgetTracker, fixture: bool
) -> LLMClient:
    if fixture:
        return MockLLMProvider(budget=budget)
    return build_llm_provider(cfg=cfg, settings=settings, budget=budget, cache_dir=None)


def prepare_internal(
    manifest: RunManifest,
    dataset: FrozenDataset,
    *,
    cfg: AppConfig,
    settings: Settings,
    guard: SpendGuard,
) -> PreparedIndex:
    root = workspace_path(manifest, "indexes", dataset.name.value, "ag")
    digest = manifest_hash(manifest)
    if (root / "index.json").exists():
        index = load_index(
            root,
            manifest_hash=digest,
            corpus=({p.passage_id for p in dataset.passages}, dataset.corpus_sha256),
        )
        guard.check_ceiling()
        return index
    return _new_index(manifest, dataset, cfg=cfg, settings=settings, guard=guard, root=root)


def _new_index(
    manifest: RunManifest,
    dataset: FrozenDataset,
    *,
    cfg: AppConfig,
    settings: Settings,
    guard: SpendGuard,
    root: Path,
) -> PreparedIndex:
    usage_path = root / "usage.jsonl"
    if usage_path.exists():
        raise IntegrityError(
            "interrupted index preparation has spend; reconcile it before a new run"
        )
    guard.check_ceiling()
    budget = BudgetTracker(
        max_llm_calls=10_000_000,
        max_tokens=manifest.ceiling.provider_tokens or 10_000_000_000,
        deadline=QueryDeadline.start(manifest.index_timeout_seconds),
    )
    capture = _index_capture(manifest, usage_path, guard)
    attach_quota(capture, RequestQuota(budget.max_tokens, manifest.prices, guard.remaining_limits))
    embedder = client_for(
        cfg, settings, budget=budget, fixture=manifest.run_kind is RunKind.FIXTURE
    )
    schema = load_bench_schema(resolve_path(manifest.extraction_schema_path))
    extractor = _extractor(cfg, manifest, settings=settings, budget=budget)
    with capture_usage(capture):
        index = prepare_ag_index(
            dataset.passages,
            corpus_sha256=dataset.corpus_sha256,
            embedder=embedder,
            extractor=extractor,
            gate=GateSpec(schema, cfg.knowledge.extract_confidence_threshold),
            index_budget=budget,
        )
    usage = ledger_from_calls(
        capture.snapshot(), elapsed_ms=index.usage.elapsed_ms, scope="indexing"
    )
    index = dataclasses.replace(index, usage=usage)
    save_index(root, index, manifest_hash=manifest_hash(manifest))
    return index


def _index_capture(manifest: RunManifest, path: Path, guard: SpendGuard) -> UsageCapture:
    return UsageCapture(
        path=path,
        before_call=guard.check_ceiling,
        payload_policy=lambda p: bounded_payload(
            p, context_tokens=manifest.context.max_context_tokens
        ),
        after_call=lambda row: guard.observe(
            AdapterResult(status=TrialStatus.ANSWERED, usage=ledger_from_calls([row]))
        ),
    )


def _extractor(
    cfg: AppConfig, manifest: RunManifest, *, settings: Settings, budget: BudgetTracker
) -> Extractor:
    if not any(a.kind is ArmKind.INTERNAL_AG for a in manifest.arms):
        return lambda _chunk: []
    schema = load_bench_schema(resolve_path(manifest.extraction_schema_path))
    extraction_cfg = cfg.model_copy(deep=True)
    extraction_cfg.llm.strong_model = (manifest.models.extraction or manifest.models.generator).id
    return llm_extractor(
        schema,
        client_for(
            extraction_cfg, settings, budget=budget, fixture=manifest.run_kind is RunKind.FIXTURE
        ),
    )


def internal_arm(
    manifest: RunManifest,
    arm: ArmSpec,
    *,
    dataset: FrozenDataset,
    index: PreparedIndex,
    cfg: AppConfig,
    settings: Settings,
) -> BenchAdapter:
    root = workspace_path(manifest, "arms", dataset.name.value, arm.name.value)
    if arm.kind is ArmKind.INTERNAL_AG:
        service = build_ag_service(
            index.bundle,
            cfg=arm_config(cfg, manifest, arm, arm_dir=root),
            settings=settings,
            known_entities=list(index.known_entities),
            allow_llm=manifest.run_kind is not RunKind.FIXTURE,
        )
        return AGArmAdapter(
            arm.name,
            service,
            index,
            trial_cache_root=root / "trials",
            timeout_ms=manifest.context.query_timeout_seconds * 1000,
            seed_supported=manifest.models.generator.supports_seed,
            seed_models=frozenset(
                p["id"] for p in manifest.models.model_dump().values() if p and p["supports_seed"]
            ),
            context_tokens=manifest.context.max_context_tokens,
        )
    return _vector_arm(
        manifest, arm, dataset=dataset, index=index, cfg=cfg, settings=settings, root=root
    )


def _vector_arm(
    manifest: RunManifest,
    arm: ArmSpec,
    *,
    dataset: FrozenDataset,
    index: PreparedIndex,
    cfg: AppConfig,
    settings: Settings,
    root: Path,
) -> VectorArmAdapter:
    ctx = manifest.context
    config = VectorArmConfig(
        arm.name,
        resolve_path(manifest.reader_prompt_path).read_text(),
        ctx.top_k,
        ctx.candidate_pool,
        ctx.max_context_tokens,
        ctx.max_llm_calls_per_query,
        ctx.max_tokens_per_query,
        ctx.query_timeout_seconds,
        manifest.models.generator.supports_seed,
    )

    def reranker(budget: BudgetTracker) -> Reranker:
        result = build_reranker(cfg.retrieval.rerank, budget=budget)
        if result is None:
            raise IntegrityError("vector_rerank requires a configured reranker")
        return result

    adapter = VectorArmAdapter(
        config,
        lambda budget: client_for(
            cfg, settings, budget=budget, fixture=manifest.run_kind is RunKind.FIXTURE
        ),
        reranker_factory=reranker if arm.rerank else None,
        usage_dir=root / "usage",
    )
    adapter.store = index.bundle.vector  # same frozen passage vectors for both baselines
    adapter.owns_store = False
    adapter.passages = {p.passage_id: p for p in dataset.passages}
    adapter.resolver = PassageResolver(dataset.passages)
    return adapter
