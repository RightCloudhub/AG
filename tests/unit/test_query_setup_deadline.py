"""The wall deadline includes setup and cache I/O, before agent dispatch."""

import threading
import time

import pytest

from agentic_graphrag.app import query_exec, query_run
from agentic_graphrag.app.contracts import QueryRequest
from agentic_graphrag.app.errors import ApiError
from agentic_graphrag.app.query_entry import open_query_stream
from agentic_graphrag.app.query_service import QueryService


@pytest.mark.parametrize("phase", ["generation", "entities", "cache"])
def test_json_setup_respects_original_subsecond_deadline(monkeypatch, phase):
    release, entered, exited = (threading.Event() for _ in range(3))
    svc = QueryService.create_offline()
    dispatched = []

    def blocked(*_args, **_kwargs):
        entered.set()
        release.wait(5)
        exited.set()
        return "0:0" if phase == "generation" else None

    from agentic_graphrag.app import query_dependencies

    targets = {
        "generation": (query_exec, "current_generation"),
        "entities": (query_dependencies, "tenant_entities"),
        "cache": (query_run, "_try_answer_cache"),
    }
    monkeypatch.setattr(*targets[phase], blocked)
    monkeypatch.setattr(query_run, "run_agent", lambda *a, **kw: dispatched.append(True))
    started = time.monotonic()
    try:
        with pytest.raises(ApiError) as error:
            svc.run_query(QueryRequest(question="Find the supply market", timeout_ms=100))
        assert error.value.status_code == 504
        assert entered.is_set() and not release.is_set()
        assert time.monotonic() - started < 0.7
        release.set()
        assert exited.wait(2)
        assert dispatched == []
    finally:
        release.set()
        svc.close()


@pytest.mark.parametrize("entry", ["http", "service"])
def test_sse_progress_precedes_generation_and_configuration_reads(monkeypatch, entry):
    svc = QueryService.create_offline()
    reads = []
    original = query_exec.current_generation

    def track(*args):
        reads.append(True)
        return original(*args)

    monkeypatch.setattr(query_exec, "current_generation", track)
    try:
        req = QueryRequest(question="Hello")
        if entry == "http":
            events, _deadline = open_query_stream(svc, req, tenant_id="default", user_id="u")
        else:
            events = svc.stream_query_events(req, tenant_id="default", user_id="u")
        assert reads == []
        assert next(events)[0] == "thinking"
        assert reads == []
        assert list(events)[-1][0] == "answer"
        assert reads
    finally:
        svc.close()


@pytest.mark.parametrize("cancel", [False, True])
def test_late_stream_admission_closes_unconsumed_iterator(monkeypatch, cancel):
    import asyncio

    from agentic_graphrag.api import sse_admission

    release, entered, closed = (threading.Event() for _ in range(3))
    svc = QueryService.create_offline()

    class Events:
        def close(self):
            closed.set()

    def blocked(*_args, deadline, **_kwargs):
        entered.set()
        release.wait(2)
        return Events(), deadline

    monkeypatch.setattr(sse_admission, "open_query_stream", blocked)

    async def exercise():
        task = asyncio.create_task(
            sse_admission.admit_stream(
                svc,
                QueryRequest(question="Hello", timeout_ms=100),
                tenant_id="default",
                user_id="u",
            )
        )
        assert await asyncio.to_thread(entered.wait, 1)
        if cancel:
            task.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else ApiError):
            await task
        release.set()
        assert await asyncio.to_thread(closed.wait, 1)

    try:
        asyncio.run(exercise())
    finally:
        release.set()
        svc.close()
