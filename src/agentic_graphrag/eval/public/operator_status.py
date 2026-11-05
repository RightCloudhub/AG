"""Distinguish pre-dispatch errors from interrupted or previously executed work."""

import json

from agentic_graphrag.config import resolve_path
from agentic_graphrag.eval.public import NOT_EXECUTED
from agentic_graphrag.eval.public.manifest import RunManifest, manifest_hash


def execution_status(manifest: RunManifest | None) -> str:
    if manifest is None:
        return "unknown (manifest could not be loaded)"
    try:
        roots = [resolve_path(p) for p in (manifest.results_dir, manifest.workspace_dir)]
        for root in roots:
            owner = root / ".agr-bench-owner.json"
            if not owner.exists():
                continue
            if json.loads(owner.read_text()).get("manifest_hash") != manifest_hash(manifest):
                return "unknown (output belongs to another manifest)"
            patterns = (
                "trials.jsonl",
                "**/usage.jsonl",
                "**/index-usage.jsonl",
                "preparation.json",
            )
            if any(p.stat().st_size for pattern in patterns for p in root.glob(pattern)):
                return "started (inspect journals before resuming)"
    except (OSError, ValueError):
        return "unknown (could not inspect journals)"
    return NOT_EXECUTED
