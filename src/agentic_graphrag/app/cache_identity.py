"""Cache identities include the effective model/configuration and prompt revisions."""

from __future__ import annotations

import hashlib

from agentic_graphrag.config import AppConfig, resolve_path


def configuration_identity(cfg: AppConfig, *, allow_llm: bool) -> str:
    digest = hashlib.sha256(cfg.model_dump_json().encode("utf-8"))
    digest.update(str(allow_llm).encode("ascii"))
    for path in sorted(resolve_path("configs/prompts").glob("*.md")):
        digest.update(path.name.encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()
