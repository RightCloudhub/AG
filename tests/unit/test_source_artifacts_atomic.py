"""Concurrent identical uploads must both durably retain their original source."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from agentic_graphrag.stores.source_artifacts import SourceArtifactStore


def test_identical_concurrent_uploads_have_distinct_staging_files(tmp_path, monkeypatch):
    import os

    store = SourceArtifactStore(tmp_path / "sources")
    rendezvous = Barrier(2)
    replace = os.replace

    def together(source, target):
        rendezvous.wait(timeout=5)
        replace(source, target)

    monkeypatch.setattr(os, "replace", together)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(store.put, "a", b"same source") for _ in range(2)]
        references = [future.result() for future in futures]
    assert references[0] == references[1]
    assert store.read("a", references[0]) == b"same source"
    assert len(list((tmp_path / "sources").glob("*/*"))) == 1
