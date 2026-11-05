"""Offline CLI and durable artifact regressions; never dispatch a live provider."""

import json
from pathlib import Path

import pytest
import yaml

from agentic_graphrag.config import Settings
from agentic_graphrag.eval.public import dataset_artifacts, factory, factory_internal
from agentic_graphrag.eval.public.accounting import ledger_from_calls
from agentic_graphrag.eval.public.composition import workspace_path
from agentic_graphrag.eval.public.corpus import IntegrityError, corpus_sha256, file_sha256
from agentic_graphrag.eval.public.dataset_artifacts import freeze_dataset, load_dataset
from agentic_graphrag.eval.public.enums import ArmName
from agentic_graphrag.eval.public.manifest import load_manifest
from agentic_graphrag.eval.public.operator import main
from agentic_graphrag.eval.public.operator_io import run_writer
from agentic_graphrag.eval.public.spend_guard import AbortRun

FIXTURE = Path(__file__).parents[1] / "fixtures/public_bench/manifest_fixture.yaml"


def fixture_manifest(tmp_path):
    source = load_manifest(FIXTURE)
    return source.model_copy(
        update={
            "workspace_dir": str(tmp_path / "workspace"),
            "results_dir": str(tmp_path / "results"),
            "questions_per_dataset": 1,
            "run_seeds": (11,),
        }
    )


def test_cli_freeze_prepare_run_resume_and_report(tmp_path, capsys):
    manifest = fixture_manifest(tmp_path)
    path = tmp_path / "manifest.yaml"
    path.write_text(yaml.safe_dump(manifest.model_dump(mode="json")))
    for command in ("freeze", "prepare", "plan", "run"):
        assert main(["--manifest", str(path), command]) == 0
    capsys.readouterr()
    journal = tmp_path / "results/trials.jsonl"
    before = journal.read_bytes()
    indexes = list((tmp_path / "workspace").rglob("index.json"))
    index_hashes = {p: file_sha256(p) for p in indexes}
    assert main(["--manifest", str(path), "resume"]) == 0
    assert journal.read_bytes() == before
    assert {p: file_sha256(p) for p in indexes} == index_hashes
    report = json.loads((tmp_path / "results/report.json").read_text())
    assert report["status"] == "complete" and report["manifest"]["run_kind"] == "fixture"
    assert report["journal_validation"]["completed"] == 18
    assert len(report["cells"]) == 18
    assert all(c["cost"]["money_per_query"]["mean"] == 0 for c in report["cells"])
    assert main(["--manifest", str(path), "promotion"]) == 0
    assert (
        json.loads((tmp_path / "results/promotion.json").read_text())["decision"] == "Not Executed"
    )


def test_interrupted_freeze_can_retry_without_accepting_partial_files(tmp_path, monkeypatch):
    manifest = fixture_manifest(tmp_path)
    spec = manifest.datasets[0]
    original = dataset_artifacts.write_jsonl

    def fail(*_args):
        raise OSError("simulated interrupted freeze")

    monkeypatch.setattr(dataset_artifacts, "write_jsonl", fail)
    with pytest.raises(OSError):
        freeze_dataset(manifest, spec)
    root = workspace_path(manifest, "frozen", spec.name.value)
    assert not root.exists()
    monkeypatch.setattr(dataset_artifacts, "write_jsonl", original)
    freeze_dataset(manifest, spec)
    assert load_dataset(manifest, spec).questions
    (root / "foreign.jsonl").write_text("{}\n")
    with pytest.raises(IntegrityError, match="unexpected"):
        load_dataset(manifest, spec)


def test_edited_freeze_metadata_cannot_replace_manifest_corpus_hash(tmp_path):
    manifest = fixture_manifest(tmp_path)
    spec = manifest.datasets[0]
    original = dataset_artifacts._convert(spec, dev=False)
    spec = spec.model_copy(update={"dev_corpus_sha256": corpus_sha256(original.passages.values())})
    manifest = manifest.model_copy(update={"datasets": (spec,)})
    freeze_dataset(manifest, spec)
    root = workspace_path(manifest, "frozen", spec.name.value)
    corpus = root / "passages-dev.jsonl"
    rows = [json.loads(line) for line in corpus.read_text().splitlines()]
    rows[0]["text"] = "unpermitted developer source"
    corpus.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    meta = json.loads((root / "freeze.json").read_text())
    meta["files"][corpus.name] = file_sha256(corpus)
    (root / "freeze.json").write_text(json.dumps(meta))
    with pytest.raises(IntegrityError, match="manifest"):
        load_dataset(manifest, spec)


def test_vector_only_preparation_does_not_extract_and_resume_reuses_index(tmp_path, monkeypatch):
    manifest = fixture_manifest(tmp_path)
    manifest = manifest.model_copy(
        update={
            "arms": (manifest.arm(ArmName.PURE_VECTOR),),
            "datasets": manifest.datasets[:1],
        }
    )
    spec = manifest.datasets[0]

    def forbidden(*_args, **_kwargs):
        raise AssertionError("unexpected index rebuild or graph extraction")

    monkeypatch.setattr(factory_internal, "llm_extractor", forbidden)
    with run_writer(manifest):
        freeze_dataset(manifest, spec)
        data = [load_dataset(manifest, spec)]
        first = factory.prepare_suite(manifest, data, settings=Settings())
        first.close()
        monkeypatch.setattr(factory_internal, "prepare_ag_index", forbidden)
        second = factory.prepare_suite(manifest, data, settings=Settings())
        assert second.indexes[spec.name].triples == ()
        second.close()


def test_prior_query_spend_blocks_indexing_before_provider_setup(tmp_path, monkeypatch):
    manifest = fixture_manifest(tmp_path)
    manifest = manifest.model_copy(
        update={
            "ceiling": manifest.ceiling.model_copy(update={"provider_tokens": 100}),
        }
    )

    def forbidden(*_args, **_kwargs):
        raise AssertionError("should stop before index preparation")

    monkeypatch.setattr(factory, "_prepare_dataset", forbidden)
    spent = ledger_from_calls([{"model_id": "m", "kind": "chat", "tokens": 100}])
    with pytest.raises(AbortRun, match="ceiling"):
        factory.prepare_suite(manifest, [], settings=Settings(), prior_usage=[spent])


def test_cli_reports_invalid_manifest_without_traceback(tmp_path, capsys):
    path = tmp_path / "invalid.yaml"
    path.write_text("invalid: [")
    assert main(["--manifest", str(path), "preflight"]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "error" and "manifest" in result["execution_status"]


def test_cli_error_after_dispatch_does_not_claim_not_executed(tmp_path, monkeypatch, capsys):
    from agentic_graphrag.eval.public import operator

    manifest = fixture_manifest(tmp_path)
    path = tmp_path / "manifest.yaml"
    path.write_text(yaml.safe_dump(manifest.model_dump(mode="json")))

    def fail_after_dispatch(m, _args):
        with run_writer(m) as root:
            (root / "trials.jsonl").write_text('{"event":"attempt_start"}\n')
            raise RuntimeError("simulated interruption after dispatch")

    monkeypatch.setattr(operator, "dispatch", fail_after_dispatch)
    assert main(["--manifest", str(path), "run"]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "error" and result["execution_status"].startswith("started")
