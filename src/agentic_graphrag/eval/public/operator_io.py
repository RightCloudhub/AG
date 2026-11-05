"""Owned benchmark output directories and one active writer per run."""

import fcntl
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from agentic_graphrag.config import resolve_path
from agentic_graphrag.eval.public.corpus import IntegrityError, is_forbidden_path
from agentic_graphrag.eval.public.manifest import RunManifest, manifest_hash


def claim_directory(path: Path, digest: str) -> None:
    if is_forbidden_path(path, resolve_path(".")):
        raise IntegrityError("benchmark output overlaps developer/demo data")
    marker = path / ".agr-bench-owner.json"
    if path.exists() and not marker.exists() and any(path.iterdir()):
        raise IntegrityError("benchmark output is not an empty or already-owned directory")
    path.mkdir(parents=True, exist_ok=True)
    if marker.exists():
        if json.loads(marker.read_text()).get("manifest_hash") != digest:
            raise IntegrityError("benchmark directory belongs to another manifest")
    else:
        with marker.open("x", encoding="utf-8") as file:
            json.dump({"manifest_hash": digest}, file)


@contextmanager
def run_writer(manifest: RunManifest) -> Iterator[Path]:
    digest = manifest_hash(manifest)
    root = resolve_path(manifest.results_dir)
    claim_directory(root, digest)
    claim_directory(resolve_path(manifest.workspace_dir), digest)
    with (root / ".writer.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise IntegrityError("another process is already writing this benchmark run") from exc
        try:
            write_json(root / "manifest.json", manifest.model_dump(mode="json"))
            yield root
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
            file.flush()
            os.fsync(file.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
