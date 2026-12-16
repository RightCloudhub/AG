"""External adapter composition; explicit corpus paths, models and isolated interpreters."""

from __future__ import annotations

import sys
from typing import Any

from agentic_graphrag.config import Settings, resolve_path
from agentic_graphrag.eval.public.adapter_external import SubprocessAdapter
from agentic_graphrag.eval.public.composition import workspace_path
from agentic_graphrag.eval.public.dataset_artifacts import FrozenDataset
from agentic_graphrag.eval.public.enums import RunKind
from agentic_graphrag.eval.public.manifest import RunManifest
from agentic_graphrag.eval.public.manifest_models import ArmSpec


def external_arm(
    manifest: RunManifest, arm: ArmSpec, *, dataset: FrozenDataset, settings: Settings
) -> SubprocessAdapter:
    external = arm.external
    assert external is not None
    fixture = manifest.run_kind is RunKind.FIXTURE
    python = sys.executable if fixture else str(resolve_path(external.python))
    backend = "stub" if fixture else external.backend
    command = [python, str(resolve_path(external.driver)), "--backend", backend]
    root = workspace_path(manifest, "arms", dataset.name.value, arm.name.value)
    config: dict[str, Any] = {
        **external.native_config,
        "mode": external.native_mode,
        "dataset": dataset.name.value,
        "models": manifest.models.model_dump(mode="json"),
        "top_k": manifest.context.top_k,
        "candidate_pool": manifest.context.candidate_pool,
        "max_context_tokens": manifest.context.max_context_tokens,
        "max_tokens_per_query": manifest.context.max_tokens_per_query,
        "max_calls_per_query": manifest.context.max_llm_calls_per_query,
        "query_timeout_seconds": manifest.context.query_timeout_seconds,
        "index_timeout_seconds": manifest.index_timeout_seconds,
        "prices": [p.model_dump(mode="json") for p in manifest.prices],
    }
    env = {
        "LLM_API_KEY": settings.llm_api_key,
        "LLM_BASE_URL": settings.llm_base_url,
        "LLM_EMBEDDING_API_KEY": settings.llm_embedding_api_key or settings.llm_api_key,
        "LLM_EMBEDDING_BASE_URL": settings.llm_embedding_base_url or settings.llm_base_url,
    }
    return SubprocessAdapter(
        arm.name,
        command,
        workdir=root,
        native_config=config,
        top_k=manifest.context.top_k,
        request_timeout=min(
            external.request_timeout_seconds, manifest.context.query_timeout_seconds
        ),
        prepare_timeout=manifest.index_timeout_seconds,
        expected_revision=None if fixture else external.package_revision,
        provider_env=env,
    )
