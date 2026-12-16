"""Exercise upload, restart, login, graph browsing and query through the Web API."""

import json

import pytest
from fastapi.testclient import TestClient
from test_knowledge_scope_stores import populate

from agentic_graphrag.app.query_service import build_default_service
from agentic_graphrag.app.wiring import _entities_from_triples, _load_triples
from agentic_graphrag.app.write_path import build_inline_worker
from agentic_graphrag.config import AppConfig, Settings, resolve_path
from agentic_graphrag.core.knowledge import KnowledgeScope
from agentic_graphrag.core.ports.stores import EntityRecord
from agentic_graphrag.stores.local_graph import LocalGraphStore
from agentic_graphrag.stores.scoped_bundle import scope_bundle
from agentic_graphrag.webapp.app import create_app


@pytest.fixture
def open_service(tmp_path, monkeypatch):
    monkeypatch.setenv("AGR_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("AGR_INGEST_INLINE", "0")
    monkeypatch.setenv("AGR_PERSIST_LOCAL_STORES", "1")
    monkeypatch.setenv("AGR_PROFILE", "offline")
    monkeypatch.setenv("AGR_ALLOW_LLM", "0")
    cfg = AppConfig()
    cfg.paths.cache_dir = str(tmp_path / "cache")
    cfg.paths.indexes_dir = str(tmp_path / "indexes")
    monkeypatch.setattr("agentic_graphrag.app.query_service.get_config", lambda: cfg)
    monkeypatch.setattr(
        "agentic_graphrag.app.query_service.get_settings", lambda: Settings(_env_file=None)
    )
    return build_default_service


def test_default_service_preserves_tenant_graph_without_rewriting_snapshot(
    open_service, tmp_path, monkeypatch
):
    service = open_service()
    scope = KnowledgeScope(tenant_id="tenant", kb_id="team")
    populate(scope_bundle(service.bundle, scope), scope)
    snapshot = tmp_path / "runtime" / "graph.json"
    before = snapshot.read_bytes()
    entities = service.bundle.graph.list_entities()
    relations = service.bundle.graph.list_relations()
    service.close()

    restarted = open_service()
    assert restarted.bundle.graph.list_entities() == entities
    assert restarted.bundle.graph.list_relations() == relations
    assert snapshot.read_bytes() == before
    restarted.close()

    def fail_persist(self):
        pytest.fail("Restoring a graph must not rewrite its snapshot")

    monkeypatch.setattr(LocalGraphStore, "_persist", fail_persist)
    open_service().close()


@pytest.mark.parametrize("kb_id", ["default", "team"])
def test_uploaded_knowledge_survives_web_restart(
    open_service, tmp_path, web_settings, mailbox, register_user, csrf_headers, kb_id
):
    def open_app(service):
        return create_app(settings=web_settings, mail=mailbox, query_service=service)

    service = open_service()
    assert service.bundle.graph.counts()["nodes"] == 37
    with TestClient(open_app(service)) as client:
        identity = register_user(client)
        if kb_id != "default":
            created = client.post(
                "/v1/knowledge-bases",
                json={"kb_id": kb_id, "name": "Team"},
                headers=csrf_headers(client),
            )
            assert created.is_success, created.text
        response = client.post(
            f"/v1/docs?kb_id={kb_id}",
            files={"files": ("saved.txt", b"Alice River is the CEO of Cedar Lab.")},
            headers=csrf_headers(client),
        )
        assert response.is_success, response.text
        task_id = response.json()["data"]["id"]
        results = build_inline_worker(service).run_once()
        assert results and all(result.error is None for result in results)
        entities = client.get(f"/v1/graph/entities?kb_id={kb_id}").json()["data"]
        assert "Alice River" in str(entities)
    relations = service.bundle.graph.list_relations()
    assert any(r.tenant_id and r.head_name == "Alice River" for r in relations)
    snapshot = tmp_path / "runtime" / "graph.json"
    before = snapshot.read_bytes()
    service.close()

    restarted = open_service()
    assert restarted.bundle.graph.list_relations() == relations
    assert snapshot.read_bytes() == before
    with TestClient(open_app(restarted)) as client:
        login = client.post(
            "/v1/auth/login",
            json={"email": "person@example.com", "password": "Correct-horse-42!"},
            headers=csrf_headers(client),
        )
        assert login.is_success, login.text
        assert client.get("/v1/me").json()["data"]["tenant_id"] == identity["tenant_id"]
        assert client.get(f"/v1/graph/entities?kb_id={kb_id}").json()["data"] == entities
        task = client.get(f"/v1/ingest-tasks/{task_id}?kb_id={kb_id}").json()["data"]
        assert task["status"] == "done"
        # The completed task stays completed; no re-extraction or embedding is needed.
        assert build_inline_worker(restarted).run_once() == []
        answer = client.post(
            "/v1/query",
            json={
                "question": "Who is the CEO of Cedar Lab?",
                "kb_id": kb_id,
                "force_agentic": True,
            },
            headers=csrf_headers(client),
        )
        assert answer.is_success, answer.text
        assert "Alice River" in answer.json()["data"]["answer"]
    restarted.close()


@pytest.mark.parametrize("profile", ["offline", "eval"])
@pytest.mark.parametrize("persist", [False, True])
def test_default_seed_startup_and_restart_after_clear(
    open_service, tmp_path, monkeypatch, profile, persist
):
    monkeypatch.setenv("AGR_PROFILE", profile)
    monkeypatch.setenv("AGR_PERSIST_LOCAL_STORES", "1" if persist else "0")
    service = open_service()
    seeds = _load_triples(resolve_path("data/processed/seed_triples.jsonl"))
    expected_names = _entities_from_triples(seeds)
    assert service.known_entities == expected_names
    assert service.bundle.graph.counts()["nodes"] == 37
    durable = persist and profile == "offline"
    snapshot = tmp_path / "runtime" / "graph.json"
    if durable:
        assert LocalGraphStore(snapshot).counts() == service.bundle.graph.counts()
    else:
        assert not snapshot.exists()
    service.bundle.graph.clear()
    before = snapshot.read_bytes() if durable else None
    service.close()

    restarted = open_service()
    assert restarted.bundle.graph.counts()["nodes"] == (0 if durable else 37)
    if durable:
        assert snapshot.read_bytes() == before
    else:
        assert restarted.known_entities == expected_names
        assert not snapshot.exists()
    restarted.close()


@pytest.mark.parametrize("next_call,nodes", [("upsert_entities", 0), ("upsert_relations", 37)])
def test_interrupted_first_seed_is_retried(open_service, tmp_path, monkeypatch, next_call, nodes):
    def crash(*args):
        raise RuntimeError("interrupted seed")

    with monkeypatch.context() as patch:
        patch.setattr(LocalGraphStore, next_call, crash)
        with pytest.raises(RuntimeError, match="interrupted seed"):
            open_service()
    snapshot = tmp_path / "runtime" / "graph.json"
    interrupted = LocalGraphStore(snapshot).counts()
    assert (interrupted["nodes"], interrupted["relationships"]) == (nodes, 0)

    restarted = open_service()
    counts = restarted.bundle.graph.counts()
    assert (counts["nodes"], counts["relationships"]) == (37, 58)
    restarted.close()


def test_legacy_snapshot_with_tenant_data_is_authoritative(open_service, tmp_path, monkeypatch):
    snapshot = tmp_path / "runtime" / "graph.json"
    graph = LocalGraphStore(snapshot)
    entity = EntityRecord(id="tenant-entity", name="Tenant data", type="Person", tenant_id="a")
    graph.upsert_entities([entity])
    legacy = json.loads(snapshot.read_text())
    legacy.pop("initialization_complete", None)
    assert legacy["version"] == 1
    snapshot.write_text(json.dumps(legacy))
    before = snapshot.read_bytes()

    def fail_persist(self):
        pytest.fail("Legacy snapshots must not be rewritten or re-seeded")

    monkeypatch.setattr(LocalGraphStore, "_persist", fail_persist)
    restarted = open_service()
    assert restarted.bundle.graph.list_entities() == [entity]
    assert snapshot.read_bytes() == before
    restarted.close()
