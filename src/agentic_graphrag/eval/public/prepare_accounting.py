"""Load every existing index's spend before admitting a missing index on resume."""

import json
from pathlib import Path

from agentic_graphrag.eval.public.accounting import UsageLedger
from agentic_graphrag.eval.public.adapters_base import PrepareReport
from agentic_graphrag.eval.public.composition import workspace_path
from agentic_graphrag.eval.public.corpus import IntegrityError
from agentic_graphrag.eval.public.dataset_artifacts import FrozenDataset
from agentic_graphrag.eval.public.enums import ArmKind
from agentic_graphrag.eval.public.manifest import RunManifest


def prior_index_usage(manifest: RunManifest, datasets: list[FrozenDataset]) -> list[UsageLedger]:
    usages = []
    for dataset in datasets:
        if any(a.kind is not ArmKind.EXTERNAL for a in manifest.arms):
            root = workspace_path(manifest, "indexes", dataset.name.value, "ag")
            usage = _internal(root)
            if usage is not None:
                usages.append(usage)
        for arm in manifest.arms:
            if arm.kind is not ArmKind.EXTERNAL:
                continue
            root = workspace_path(manifest, "arms", dataset.name.value, arm.name.value)
            usage = _external(root)
            if usage is not None:
                usages.append(usage)
    return usages


def _internal(root: Path) -> UsageLedger | None:
    marker = root / "index.json"
    if marker.exists():
        return UsageLedger.model_validate(json.loads(marker.read_text())["usage"])
    _reject_interrupted(root / "usage.jsonl")
    return None


def _external(root: Path) -> UsageLedger | None:
    marker = root / "preparation.json"
    if marker.exists():
        return PrepareReport.model_validate_json(marker.read_text()).usage
    _reject_interrupted(root / "index-usage.jsonl")
    return None


def _reject_interrupted(path: Path) -> None:
    if path.exists():
        raise IntegrityError(
            "interrupted index preparation has a usage ledger; reconcile it before new dispatch"
        )
