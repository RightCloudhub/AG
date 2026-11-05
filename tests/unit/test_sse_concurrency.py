"""HTTP regression: a blocked SSE pipeline cannot monopolize the ASGI event loop."""

import asyncio
import threading

import httpx

from agentic_graphrag.api.app import create_app
from agentic_graphrag.app import query_stream
from agentic_graphrag.app.query_service import QueryService


def test_blocked_http_stream_keeps_health_and_json_query_responsive(monkeypatch):
    started, release, finished = (threading.Event() for _ in range(3))
    original = query_stream.iter_query_progress

    def blocked(*args, **kwargs):
        started.set()
        release.wait(5)
        finished.set()
        yield from original(*args, **kwargs)

    monkeypatch.setattr(query_stream, "iter_query_progress", blocked)
    svc = QueryService.create_offline()
    svc.enable_cache = False
    app = create_app(query_service=svc)

    async def exercise():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            stream = asyncio.create_task(
                client.post(
                    "/v1/query/stream",
                    json={"question": "Who leads Apex Holdings?", "mode": "deep"},
                )
            )
            try:
                assert await asyncio.to_thread(started.wait, 2)
                responses = await asyncio.wait_for(
                    asyncio.gather(
                        client.get("/healthz"),
                        client.post("/v1/query", json={"question": "Hello"}),
                    ),
                    timeout=2,
                )
                assert all(r.status_code == 200 for r in responses)
                assert not finished.is_set(), "HTTP requests waited for the blocked pipeline"
            finally:
                release.set()
                response = await asyncio.wait_for(stream, timeout=5)
            assert "event: thinking" in response.text and "event: answer" in response.text

    try:
        asyncio.run(exercise())
    finally:
        release.set()
        svc.close()
