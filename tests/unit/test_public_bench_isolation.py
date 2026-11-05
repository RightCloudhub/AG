"""Untrusted dataset IDs cannot select paths used for benchmark cleanup."""

from pathlib import Path

from agentic_graphrag.app.query_service import QueryService
from agentic_graphrag.config import Settings, get_config
from agentic_graphrag.core.reasoning import ReasoningChain
from agentic_graphrag.eval.public.adapter_ag import AGArmAdapter
from agentic_graphrag.eval.public.composition import isolated_bundle
from agentic_graphrag.eval.public.enums import ArmName, DatasetName
from agentic_graphrag.eval.public.indexing import PreparedIndex
from agentic_graphrag.eval.public.records import QuestionInput


def test_trial_cache_is_fresh_and_cannot_escape_owned_root(tmp_path, monkeypatch):
    root = tmp_path / "cache"
    root.mkdir()
    victim = tmp_path / "victim"
    victim.mkdir()
    marker = victim / "keep.txt"
    marker.write_text("unrelated data")
    bundle = isolated_bundle()
    svc = QueryService(cfg=get_config(), settings=Settings(), bundle=bundle)
    index = PreparedIndex(bundle, frozenset(), "hash", (), {}, frozenset())
    adapter = AGArmAdapter(ArmName.AG_SINGLE_TIER, svc, index, trial_cache_root=root)
    paths = []

    def answer(service, request, **_kwargs):
        path = Path(service.cfg.paths.cache_dir)
        paths.append(path)
        path.mkdir(parents=True, exist_ok=True)
        return ReasoningChain(question=request.question)

    monkeypatch.setattr(QueryService, "run_query_chain", answer)
    question = QuestionInput(
        dataset=DatasetName.HOTPOTQA, question_id="x/../../victim", question="Who?"
    )
    adapter.answer(question, run_seed=11)
    adapter.answer(question, run_seed=11)
    assert marker.read_text() == "unrelated data"
    assert len(set(paths)) == 2
    assert all(p.resolve().is_relative_to(root.resolve()) for p in paths)
    assert all(not p.exists() for p in paths)
