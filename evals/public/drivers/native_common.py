"""Pinned native index identity and corpus-only transport helpers."""

import hashlib
import importlib.metadata
import json
from pathlib import Path


def version_info(package):
    dist = importlib.metadata.distribution(package)
    direct = json.loads(dist.read_text("direct_url.json") or "{}")
    return dist.version, direct.get("vcs_info", {}).get("commit_id")


def load_corpus(path):
    with open(path, encoding="utf-8") as file:
        return [json.loads(line) for line in file if line.strip()]


def index_identity(request):
    return {
        "corpus_sha256": request["corpus_sha256"],
        "config_sha256": hashlib.sha256(
            json.dumps(request["config"], sort_keys=True).encode()
        ).hexdigest(),
    }


def check_index(request):
    marker = Path(request["workdir"]) / "prepared.json"
    if request.get("load_only"):
        if not marker.exists() or json.loads(marker.read_text()) != index_identity(request):
            raise ValueError("native index is missing or belongs to another corpus/configuration")
    elif any(marker.parent.iterdir()) or Path(request["usage_path"]).exists():
        raise ValueError("native index operation already exists; use a fresh owned workspace")
    return marker
