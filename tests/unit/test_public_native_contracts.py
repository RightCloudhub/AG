"""Source-reviewed native bindings tested with package stubs and no network."""

import importlib
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

DRIVERS = Path(__file__).parents[2] / "evals/public/drivers"


@pytest.fixture
def native(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(DRIVERS))
    common = importlib.import_module("native_common")
    monkeypatch.setattr(common, "version_info", lambda _package: ("pinned-fixture", "commit"))
    corpus = tmp_path / "corpus.jsonl"
    corpus.write_text(json.dumps({"passage_id": "p1", "title": "Title", "text": "Text"}) + "\n")
    index = tmp_path / "index"
    index.mkdir()
    return dict(
        corpus_path=str(corpus),
        workdir=str(index),
        corpus_sha256="digest",
        usage_path=str(tmp_path / "index-usage.jsonl"),
        limits={"tokens": 1000, "money": 1},
        config=dict(
            mode="hybrid",
            top_k=5,
            candidate_pool=30,
            max_context_tokens=8000,
            models={"generator": {"id": "g"}, "embedding": {"id": "e", "dimensions": 8}},
            dataset="hotpotqa",
            index_timeout_seconds=60,
            query_timeout_seconds=10,
            max_tokens_per_query=1000,
            max_calls_per_query=5,
            prices=[],
        ),
    )


def _install(monkeypatch, name, **values):
    module = ModuleType(name)
    vars(module).update(values)
    monkeypatch.setitem(sys.modules, name, module)


def test_lightrag_uses_one_native_query_and_preserves_context_sources(native, monkeypatch):
    seen = []

    async def statuses(ids):
        return [{"status": "processed"} for _ in ids]

    class RAG:
        def __init__(self, **kwargs):
            assert kwargs["enable_llm_cache"] is False
            assert kwargs["enable_llm_cache_for_entity_extract"] is False
            self.doc_status = SimpleNamespace(get_by_ids=statuses)

        async def initialize_storages(self):
            pass

        async def finalize_storages(self):
            pass

        async def ainsert(self, docs, *, ids, file_paths):
            assert docs == ["Title\nText"] and ids == file_paths == ["p1"]

        async def aquery_llm(self, question, param):
            seen.append((question, param))
            return {
                "llm_response": {"content": "Answer: x"},
                "data": {"chunks": [{"file_path": "p1", "content": "Text"}]},
            }

    _install(monkeypatch, "lightrag", LightRAG=RAG, QueryParam=SimpleNamespace)
    _install(monkeypatch, "lightrag.utils", EmbeddingFunc=lambda **kw: kw)
    backend = importlib.import_module("native_lightrag").LightRAGBackend()
    try:
        assert backend.prepare(native)["passages"] == 1
        result = backend.answer(
            {"question": "q", "top_k": 5, "run_seed": 42, "usage_path": native["usage_path"] + "-q"}
        )
        assert len(seen) == 1 and result["prediction"] == "Answer: x"
        assert result["retrieved"] is None and result["context"][0]["passage_id"] == "p1"
        assert seen[0][1].enable_rerank is False
    finally:
        backend.close()


def test_hipporag_uses_native_qa_and_clears_query_embedding_cache(native, monkeypatch):
    calls = []

    class RAG:
        def __init__(self, **kw):
            assert kw["global_config"].qa_top_k == 5
            assert kw["global_config"].retrieval_top_k == 30
            assert kw["global_config"].max_retry_attempts == 0
            assert kw["extraction_llm"].role == "extraction"
            self.chunk_embedding_store = SimpleNamespace(get_all_ids=lambda: ["p1"])

        def index(self, *, docs):
            calls.append(docs)

        def rag_qa(self, *, queries):
            assert self.query_to_embedding == {"triple": {}, "passage": {}}
            calls.append(queries)
            return [SimpleNamespace(docs=["Title\nText"])], ["Reason\nAnswer: x"], {}

        def close(self):
            pass

    _install(monkeypatch, "hipporag", HippoRAG=RAG)
    _install(monkeypatch, "hipporag.utils.config_utils", BaseConfig=SimpleNamespace)
    backend = importlib.import_module("native_hipporag").HippoRAG2Backend()
    try:
        backend.prepare(native)
        backend.rag.query_to_embedding = {"old-question": "old-answer"}
        result = backend.answer(
            {"question": "q", "run_seed": 42, "usage_path": native["usage_path"] + "-q"}
        )
        assert calls == [["Title\nText"], ["q"]]
        assert result["prediction"] == "Reason\nAnswer: x"
        assert result["context"] == result["retrieved"]
        assert result["score"] is None
    finally:
        backend.close()


def test_native_money_limit_is_remaining_run_budget(native, monkeypatch):
    import httpx

    def forbidden(*_args, **_kwargs):
        raise AssertionError("provider request should not be dispatched")

    monkeypatch.setattr(httpx.Client, "post", forbidden)
    provider = importlib.import_module("native_provider").Provider(native["config"])
    provider.config["prices"] = [
        {"model_id": "g", "prompt_per_million": 1, "completion_per_million": 1}
    ]
    provider.begin({**native, "limits": {"tokens": 100000, "money": 0.000001}}, indexing=True)
    monkeypatch.setenv("LLM_API_KEY", "fixture")
    with pytest.raises(RuntimeError, match="money ceiling"):
        provider.chat([{"role": "user", "content": "q"}], max_tokens=10)
    assert provider.calls == []
    assert not Path(native["usage_path"]).exists()
