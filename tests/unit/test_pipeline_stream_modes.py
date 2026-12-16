"""Stream modes follow graph capabilities without changing offline progress."""

from unittest.mock import patch

from langgraph.graph.state import CompiledStateGraph
from test_multi_runtime import setup_run

from agentic_graphrag.agent.options import QueryOptions
from agentic_graphrag.agent.pipeline import iter_query_progress
from agentic_graphrag.app.contracts import QueryRequest
from agentic_graphrag.app.query_service import QueryService


def _offline_events():
    service = QueryService.create_offline()
    try:
        return list(
            service.stream_query_events(
                QueryRequest(
                    question="Who is the CEO of the parent company of BrightLink Logistics?",
                    force_agentic=True,
                ),
                tenant_id="default",
                user_id="u",
            )
        )
    finally:
        service.close()


def test_single_stream_requests_only_updates_and_values():
    with patch.object(
        CompiledStateGraph, "stream", autospec=True, side_effect=CompiledStateGraph.stream
    ) as stream:
        events = _offline_events()
    assert events[-1][0] == "answer"
    assert stream.call_count == 1
    assert stream.call_args.kwargs["stream_mode"] == ["updates", "values"]


def test_multi_stream_requests_custom_and_delivers_branch_events(monkeypatch):
    deps, config, _, _ = setup_run(monkeypatch)
    with patch.object(
        CompiledStateGraph, "stream", autospec=True, side_effect=CompiledStateGraph.stream
    ) as stream:
        events = list(
            iter_query_progress(
                "Who leads Acme?",
                deps.executor,
                deps.llm,
                options=QueryOptions(
                    force_agentic=True,
                    allow_llm=True,
                    tenant_id="tenant",
                    agent_config=config,
                    guard_cfg=deps.guard_cfg,
                ),
            )
        )
    assert stream.call_args_list[0].kwargs["stream_mode"] == ["updates", "values", "custom"]
    assert any(kind == "sub_question" and value["branch_id"] for kind, value in events)


def test_single_stream_preserves_ordered_event_names_and_payload_keys(monkeypatch):
    events = _offline_events()
    original_stream = CompiledStateGraph.stream

    def legacy_stream(graph, *args, **kwargs):
        kwargs["stream_mode"] = ["updates", "values", "custom"]
        return original_stream(graph, *args, **kwargs)

    monkeypatch.setattr(CompiledStateGraph, "stream", legacy_stream)
    legacy = _offline_events()
    assert events[-1][0] == legacy[-1][0] == "answer"
    assert sum(kind == "sub_question" for kind, _ in events) >= 2
    assert [(kind, sorted(payload)) for kind, payload in events] == [
        (kind, sorted(payload)) for kind, payload in legacy
    ]
