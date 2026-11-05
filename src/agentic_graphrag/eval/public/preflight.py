"""Read-only live-run admission: pins, corpus, environment, prices and scale."""

from __future__ import annotations

import hashlib

from agentic_graphrag.config import resolve_path
from agentic_graphrag.eval.public.corpus import check_sources, file_sha256, is_forbidden_path
from agentic_graphrag.eval.public.dataset_artifacts import source_paths
from agentic_graphrag.eval.public.enums import ArmKind, RunKind
from agentic_graphrag.eval.public.manifest import RunManifest
from agentic_graphrag.eval.public.manifest_models import ExternalSpec

PIN_LENGTH = 40


def implementation_hash() -> str:
    digest = hashlib.sha256()
    roots = (resolve_path("src/agentic_graphrag"), resolve_path("evals/public/drivers"))
    for root in roots:
        for path in sorted(root.rglob("*.py")):
            digest.update(str(path.relative_to(resolve_path("."))).encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


def preflight_blockers(manifest: RunManifest, *, has_credentials: bool) -> list[str]:
    if manifest.run_kind is RunKind.FIXTURE:
        return []
    out = [] if has_credentials else ["no live LLM credentials (LLM_API_KEY) configured"]
    out.extend(_pins(manifest))
    out.extend(_cost(manifest))
    out.extend(_data(manifest))
    if manifest.run_kind is RunKind.FINAL and not manifest.promotion.declared:
        out.append("B-10 promotion bounds not predeclared")
    for arm in manifest.arms:
        if arm.external:
            out.extend(_external(arm.external))
    if manifest.execution.workers != 1 and any(a.external for a in manifest.arms):
        out.append(
            "native subprocess arms require workers=1; their prepared file stores are serialized"
        )
    if manifest.cache.warmup_queries:
        out.append("warmup_queries must be 0; prepared indexes are loaded before measurement")
    return out


def _pins(manifest: RunManifest) -> list[str]:
    return _protocol(manifest) + _artifacts(manifest) + _models(manifest)


def _protocol(manifest: RunManifest) -> list[str]:
    out: list[str] = []
    protocol = manifest.protocol
    if not protocol.verified or len(protocol.upstream_revision or "") != PIN_LENGTH:
        out.append("upstream protocol revision UNVERIFIED")
    if protocol.scorer != "hipporag2_qa_em_f1":
        out.append("scorer must name the pinned hipporag2_qa_em_f1 protocol")
    if manifest.implementation_sha256 != implementation_hash():
        out.append("implementation SHA256 is missing or differs from this checkout")
    if manifest.execution.hardware == "UNVERIFIED":
        out.append("hardware/concurrency manifest is UNVERIFIED")
    return out


def _artifacts(manifest: RunManifest) -> list[str]:
    out = []
    required = {
        manifest.base_config_path,
        manifest.extraction_schema_path,
        manifest.reader_prompt_path,
        "uv.lock",
    }
    required.update(
        str(p.relative_to(resolve_path("."))) for p in resolve_path("configs/prompts").glob("*.md")
    )
    for name in sorted(required | set(manifest.artifact_hashes)):
        path = resolve_path(name)
        if not path.is_file() or manifest.artifact_hashes.get(name) != file_sha256(path):
            out.append(f"artifact SHA256 missing or changed: {name}")
    return out


def _models(manifest: RunManifest) -> list[str]:
    out = []
    models = manifest.models
    pins = [models.generator, models.embedding, models.reranker, models.extraction, models.verifier]
    if any(a.kind is ArmKind.INTERNAL_AG for a in manifest.arms) and (
        not models.extraction or not models.verifier
    ):
        out.append("AG arms require explicit extraction and verifier models")
    out.extend(f"{p.id}: model revision UNVERIFIED" for p in pins if p and not p.revision)
    return out + _model_services(manifest)


def _model_services(manifest: RunManifest) -> list[str]:
    models = manifest.models
    out = []
    if (
        any(a.external and a.external.backend == "lightrag" for a in manifest.arms)
        and not models.embedding.dimensions
    ):
        out.append("LightRAG requires the embedding model's dimensions")
    if models.reranker and models.reranker.provider == "http" and not manifest.rerank_endpoint:
        out.append("pinned reranker endpoint is missing")
    return out


def _cost(manifest: RunManifest) -> list[str]:
    out: list[str] = []
    ceiling = manifest.ceiling
    if ceiling.money is None or ceiling.provider_tokens is None:
        out.append("B-12 cost ceiling (money and provider tokens) not recorded")
    if not manifest.prices:
        out.append("no dated model prices in the manifest")
    pins = manifest.models.model_dump().values()
    for pin in pins:
        if pin is None or pin["provider"] == "lexical":
            continue
        price = manifest.price_for(pin["id"])
        if price is None or price.source == "UNVERIFIED":
            out.append(f"{pin['id']}: dated model prices/source are missing")
        elif price.currency != ceiling.currency:
            out.append(f"{pin['id']}: price currency differs from the cost ceiling")
    return out


def _data(manifest: RunManifest) -> list[str]:
    out: list[str] = []
    for spec in manifest.datasets:
        out.extend(check_sources(spec, source_paths(spec), resolve_path(".")))
        if not spec.dev_questions_path:
            out.append(f"{spec.name}: independent development questions are missing")
        if "UNVERIFIED" in spec.license or "Pending" in spec.license:
            out.append(f"{spec.name}: dataset-specific license review is Pending")
        if not spec.corpus_sha256 or not spec.dev_corpus_sha256:
            out.append(f"{spec.name}: final/development corpus hashes are missing")
    for path in (manifest.workspace_dir, manifest.results_dir):
        if is_forbidden_path(resolve_path(path), resolve_path(".")):
            out.append("benchmark paths overlap developer/demo data")
    return out


def _external(spec: ExternalSpec) -> list[str]:
    out: list[str] = []
    if len(spec.package_revision or "") != PIN_LENGTH:
        out.append(f"{spec.package}: external package revision UNVERIFIED")
    lock, python = resolve_path(spec.lock_file), resolve_path(spec.python)
    if not lock.is_file() or spec.lock_sha256 != file_sha256(lock):
        out.append(f"{spec.package}: isolated environment lock is missing or changed")
    if not python.is_file():
        out.append(f"{spec.package}: isolated interpreter is not installed")
    if spec.backend not in {"lightrag", "hipporag2"}:
        out.append("a live external arm cannot use the offline stub")
    forbidden = {
        "working_dir",
        "save_dir",
        "llm_model_func",
        "embedding_func",
        "vector_db_storage_cls_kwargs",
        "kv_storage",
        "graph_storage",
        "vector_storage",
        "workspace",
        "doc_status_storage",
    }
    if forbidden & set(spec.native_config.get("init", {})):
        out.append("external init overrides a runner-owned provider or storage boundary")
    return out
