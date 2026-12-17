# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

AgenticGraphRAG — a graph-augmented multi-hop reasoning QA system: knowledge graph as structured memory, an agent loop (plan → execute → reflect → guardrails) as the decision brain. Python 3.12+, Pydantic v2, LangGraph, FastAPI. Primary docs (README, PRD, plan/, docs/) are written in Chinese; code and comments are English. Current status and acceptance boundaries: `docs/reviews/IMPORTANT.md`; historical records: `CHANGELOG.md`; doc index: `docs/README.md`.

## Commands

```bash
# Setup (single entry point; uv-locked deps + .env + health check; idempotent)
./scripts/setup.sh            # deps default to dev,webapp; --extras dev for core only
source .venv/bin/activate
python scripts/doctor.py      # env health check (--json / --strict); CI uses uv sync --locked

# Lint / format (CI-enforced)
ruff check src tests scripts
ruff format --check src tests scripts
mypy                              # all src modules, strict + Pydantic models
# Optional local JS validation; CI runs this with a pinned standalone checker.
npx --yes --package=typescript@5.9.3 tsc --project web/jsconfig.json
node scripts/check_web_templates.mjs   # compile every Vue string template with the vendored build
node scripts/build_lucide_icons.mjs --source <lucide-static>/icon-nodes.json   # regenerate the vendored Lucide icon subset

# Tests (CI gate: unit tests + coverage ≥80%). tests/ contains only tests/unit.
# Includes current Web structure, injection safety, and offline JS runtime checks.
pytest tests/unit --cov=agentic_graphrag --cov-fail-under=80 -q
pytest tests/unit/test_scoring.py -q          # single file
pytest tests/unit -k "guardrails" -q          # by keyword

# Hard code-metrics gate (file ≤300 lines, function ≤50, nesting ≤3, ≤3 positional params, CC ≤10) — CI-enforced
python scripts/check_code_metrics.py

# Offline eval floor (CI job eval-offline): ≥30/31 on poc_cases, with and without --enable-triage
agr-run-cases --no-llm --memory-graph --cases evals/datasets/poc_cases.jsonl
python scripts/check_eval_floor.py reports/poc_accuracy.json --min-correct 30 --total 31
# G2 floor (200 cases, CI-enforced): ≥196/200 with pilot triples. CI also floors the unseen-form
# probes (probe_compositional ≥52/54, probe_negative ≥19/20) and runs audit_gold --max-flagged 0.
agr-run-cases --no-llm --memory-graph --cases evals/datasets/g2_all.jsonl --seed-triples data/processed/pilot_triples.jsonl

# Architecture A/B (required for retrieval/planning/critic/generation changes): paired McNemar
python scripts/eval_compare.py reports/base.jsonl reports/cand.jsonl --cases evals/datasets/g2_all.jsonl
python scripts/audit_gold.py evals/datasets/g2_all.jsonl --triples data/processed/pilot_triples.jsonl  # gold-label defects
# Experiment switches: AGR_RERANK=none|lexical|http|local (default none; live promotion gated by
# reports/rerank_eval.md via scripts/rerank_eval.py), AGR_CRITIC_MODE=planned|llm|tiered|offline
# (default planned), and the
# requirement register (guardrails.requirement_register, default off) — see docs/design/ARCH_OPTIMIZATION_V2.md

# Offline dev loop — deterministic, no LLM, no Docker (run-cases loads seed triples itself)
agr-run-cases --no-llm                        # configured cases → reports/poc_run.jsonl + accuracy
agr-query --no-llm "Who is the CEO of Apex Holdings?"
python -m agentic_graphrag score

# Knowledge pipeline (offline seed variant; full extraction needs LLM_API_KEY + Neo4j)
agr-ingest
agr-build-graph --triples data/processed/seed_triples.jsonl --no-llm   # falls back to memory graph if Neo4j down; --memory-graph forces
agr-index --no-embed

# API + Web workspace
agr-api                                       # http://localhost:8000/web ; POST /v1/query ; POST /v1/query/stream (SSE); /healthz

# Enterprise ops (ENT-01…08; offline-friendly)
AGR_INGEST_INLINE=1 agr-webapp             # process uploads with the API's stores, including graph extraction
agr-webapp-seed --email admin@example.com  # create the first Web account (password: AGR_DEMO_PASSWORD or hidden prompt)
PYTHONPATH=src python -m agentic_graphrag.knowledge.ingest_worker --once   # standalone indexing worker; requires shared stores
PYTHONPATH=src python scripts/prune_data_files.py --dry-run                # retention pruning per configs/default.yaml retention:

# Infra (optional; only live paths need it)
docker compose up -d                          # Neo4j 7474/7687 (neo4j/agentic-graphrag), Qdrant 6333

# Verification scripts
./scripts/verify_all.sh --help                 # master verification pack options
PYTHONPATH=src .venv/bin/python scripts/p3_ev_offline.py
```

All subcommands are also reachable as `python -m agentic_graphrag <command>` (ingest, reconcile, reindex, migrate-doc-ids, build-graph, index, run-cases, run-baseline, score, eval, eval-paraphrase, gen-cases, pilot-triples, badcase, spotcheck, score-spotcheck, export-reasoning-schema, query). Only some have `agr-*` console scripts — `score`, `spotcheck`, `score-spotcheck`, `export-reasoning-schema`, `reconcile`, `reindex`, `migrate-doc-ids` and `eval-paraphrase` are `python -m` only. `pyproject.toml` sets `pythonpath = ["src"]` for pytest, so tests run without install; scripts use `PYTHONPATH=src`.

## Architecture

### Optional Web product (ADR-007)

`webapp/` owns an independent SQLAlchemy/Alembic identity database, Cookie sessions,
CSRF, users, tenants, invitations and API keys. Install `.[webapp]` and run `agr-webapp`;
core `agr-api`, CLI and offline eval do not import or initialize it. Only the Web business
adapter imports core API routers; it passes the existing string `tenant_id`/`user_id` context.
Strict typing and the full unit suite use `.[dev,webapp,summary,contracts]`. The offline eval CI job
installs only the core package. See `docs/ops/WEBAPP.md` and `plan/workstreams/multitenant-webapp.md`
for configuration and staged delivery.

### The offline/live duality (read this first)

Offline backends are the default. CI uses deterministic fixtures without live services:

| Layer | Offline (default) | Live (opt-in) |
|---|---|---|
| Graph | `InMemoryGraphStore` + `data/processed/seed_triples.jsonl` | Neo4j |
| Vector | in-memory + persisted embeddings if present | Qdrant |
| LLM | `MockLLMProvider` + offline answer heuristics | real provider (OpenAI-compatible) |

Fulltext uses process-local BM25 for `offline`/`eval` and shared-file BM25 for `live`/`hybrid`; the doc store is file-backed. `create_bundle()` and `create_live_bundle()` fail when a requested backend is unavailable. The legacy `allow_memory_graph_fallback=True` option is rejected; choose an explicit profile.

`AGR_PERSIST_LOCAL_STORES=1` adds write-through JSON persistence to the memory graph and restores
memory vector/BM25 indexes from document checkpoints at startup, without model calls. The Web launcher
`scripts/run_webapp.sh` enables it by default; other entry points leave it opt-in, and `eval` ignores it.
Files live under `runtime_dir(cfg)`; use one API process with its inline worker (ADR-013).

**Runtime profiles** (`bootstrap/profile.py`): `AGR_PROFILE=offline|live|hybrid|eval` picks one row of `CAPABILITY_MATRIX` (graph/vector backends, caches, seed graph). Legacy `AGR_USE_LIVE_STORES=1` maps to `live`; default is `offline`. `AGR_ALLOW_LLM=1` enables real models independently of the storage profile. Legacy strong/light requires a non-placeholder `LLM_API_KEY` unless `LLM_AUTH_REQUIRED=false` explicitly enables a local unauthenticated service; configured model roles validate each provider's own authentication requirements. `agr-api` builds `QueryService.create_for_profile()` via `build_default_service()`; unavailable requested backends or required credentials fail startup. Neo4j + memory vectors must be declared as `hybrid`. CLI equivalents are `--no-llm` / `--neo4j` / `--memory-graph`; `agr-run-cases` runs through `QueryApp` with the `eval` profile (`--direct` = legacy loop call).

The offline answer path (`generation/offline_answer.py` + `generation/offline_heuristics/rules_*.py`) is a large rule set hardcoded to the demo corpus in `data/raw/` — it exists to make `--no-llm` evals deterministic, is excluded from coverage, and is **not** the production path. Don't "fix" live-LLM behavior by editing it, and vice versa.

### Composition root and protocols

`bootstrap/` is the composition root (`build_stores(profile)` → `stores/factory.create_bundle(graph, vector)`, which pings live backends and never falls back). Application code depends only on the ports in `core/ports/stores.py` (`GraphStore`, `VectorStore`, `FulltextStore`, `DocStore`; `stores/interfaces.py` is an alias). Layering: drivers (`api/`, `cli/`, eval, workers) → `app/` (QueryApp/IngestApp/ReviewApp) → domain (`agent/`, `retrieval/`, `generation/`, `knowledge/`) → `core/` (contracts, ports, domain events; imports nothing else in the project). Old module paths (`api.service*`, `api.schemas`, `api.errors`, `retrieval.contracts`, `generation.trace`, `stores.interfaces`, `stores.scheduling_protocols`, `llm.interfaces`, `llm.budget*`, `generation.audit_store`, `observability.audit_events/redaction`, `retention`, `agent.loop_stream`) are `sys.modules` aliases of the new ones — import from the new locations in new code. See `docs/design/REFACTOR_PLAN.md` — never on Neo4j/Qdrant client types. Live backends are imported lazily inside the factory so offline paths don't need those deps at runtime. Neo4j is split `neo4j_store` / `neo4j_queries` / `neo4j_codec` / `neo4j_documents` / `neo4j_mutation`; Qdrant lives inside `vector_store.py` (there is no `qdrant_store.py`).

### Query flow

`api/routes/query.py` → `QueryService` a.k.a. `QueryApp` (`app/query_service.py`, holds the bundle + audit store + review queue + retrieval cache + multi-tenant budget) → `agent/pipeline.py` (`iter_query_progress`; `loop.run_query()` just drains it — streaming and non-streaming share one implementation):

0. **Chitchat short-circuit** (`agent/chitchat.py`) runs *before* triage in the pipeline router: greetings/capability questions skip retrieval entirely, even under `force_agentic`.
1. **Scope, strategy, and tier policy** (`app/knowledge_scope.py`, `query_selection.py`, `query_policy.py`, `agent/triage.py`) pin the knowledge base, documents, model revision and `KnowledgeSnapshot`. Global intent/`strategy=global` uses the bounded summary map-reduce/verifier pipeline (`agent/global_query.py`). For local queries, omitted/`auto` mode follows configured triage, `fast` enables conservative tier routing, and `deep` forces the configured deep engine (`force_agentic` remains compatible; explicit `fast`/`auto` + `force_agentic` is rejected). Fast execution (`agent/fast_policy.py`, `agent/retrieval_run.py`) uses vector + BM25 → RRF → rerank → one synthesis attempt and carries evidence/spend into deep escalation. Live deep remains classic agentic unless the requirement register is explicitly enabled; offline keeps deterministic agentic.
2. **Agentic** = LangGraph `StateGraph`: `planner → executor → critic → (loop back to executor | answer)`, plus `answer → executor` once when the composer reports a structured `evidence_gap` (`generation/verdict.py`) and hops remain. `AgentState` is defined once, versioned, in `agent/state.py` (v4: `chain`/`evidence`/`register_runtime`/`memory` carry typed models; `state_serde.py` + `state_migration.py` keep v1/v2/v3 checkpoints loadable), compiled with a checkpointer (`agent/checkpointer.py`: process-local `MemorySaver` by default, optional SQLite via the `.[sqlite-checkpoint]` extra). Node handlers live in `agent/loop_runtime.py`/`loop_handlers.py`; `loop.py` only wires the graph. Planner emits a DAG (`agent/plan_dag.py`) that can gain sub-questions mid-run.
   Live `single` keeps this DAG unless `guardrails.requirement_register.enabled=true`; `agent.mode=multi` explicitly selects the blackboard/Send graph with an enabled LLM. Multi entry role clients and Fast Path limits are opt-in. Child budgets account directly to the query root and role clients preserve shared circuits. Remaining rollout limits and validation: `docs/reviews/ARCH_V3_MULTI_INTEGRATION.md`.
3. **Executor** (`agent/executor.py` + `executor_plan.py`/`executor_dispatch.py`, every tool call goes through `ToolRegistry.invoke()` in `agent/tools/registry.py`, which supports middleware) fans out to three retrievers — vector, graph beam search (`retrieval/graph.py` + `graph_beam`/`graph_paths`/`graph_relation`) and BM25 (`retrieval/fulltext.py`), with shared chunk-hit→`Candidate` construction in `retrieval/chunk_hits.py` — fused via RRF (`retrieval/fusion.py`), optionally reranked (`retrieval/rerankers.py` + `rerank_base`/`rerank_http`/`rerank_local`/`rerank_text`; `retrieval.rerank.kind` = `none|lexical|http|local`, default `none`), through `RetrievalCache` (`retrieval/cache.py`, invalidated by index version). `retrieval/provenance.py` surfaces each graph edge's source-chunk citations (ARCH_OPTIMIZATION_V2 O-6) on the candidate.
4. **Guardrails** (`agent/guardrails.py`, config `guardrails:` section): max hops, max LLM calls, token budget (`governance/budget.py`, tenant-level in `governance/budget_policy.py`), timeout, recursion limit; the optional requirement register (`agent/register_*.py`, `guardrails.requirement_register`, default off) layers evidence tracking and verification on top. `llm/circuit.py` is a consecutive-failure circuit breaker on the live LLM HTTP client.

**All three retrievers return the same `Candidate` shape** (`core/evidence.py`) — fusion, agent memory, citation binding, and eval evidence-recall all consume it. Adding a retriever means conforming to that contract, not inventing a new one.

The output contract is `ReasoningChain` (`core/reasoning.py`); its JSON Schema is `configs/schema/reasoning_chain_v1.json` (regenerate with `export-reasoning-schema`). Chains are persisted to the audit store (`governance/audit_store.py`) and carry `metadata.prompt_versions` (content hashes of every `configs/prompts/*.md` used); `POST /v1/feedback` links user feedback to a chain and enqueues inaccurate ones into the review queue.

Live critic, writer and entailment prompts use `core/evidence_prompt.py`: bounded attributed
source spans retain qualifiers, short evidence labels are unique within each model request,
and labels are restored to original candidate IDs before citation validation and persistence.
`generation/citation_context.py` binds at most two already retrieved graph context edges when
an attributed source fragment names an intermediary; citation and entailment gates still apply.
The critic advances covered sub-questions through pending plan nodes; synthesis belongs to
the final answer stage. Required facts come from the original question. Broad business-connection
retrieval preserves all relation categories.

The default `planned` critic mode advances only attributed, unambiguous single-valued
canonical graph relations in intermediate plan nodes. Final/global decisions and uncertain
or qualified questions still call the LLM; writer citation and entailment gates remain enabled.
QueryService owns credential-partitioned HTTP pools across queries; each query retains its own
provider budget and usage. REST and SSE share a monotonic deadline that limits HTTP phases;
completed usage settles before cancellation rejects a late reply.

`app/query_persistence.py` publishes versioned source artifacts and an explicit audit receipt.
`audit_required=true` fails with `AUDIT_UNAVAILABLE` unless durable audit succeeds. Deletion is
rechecked before the terminal result and during source/audit reads; tombstones override rollback.
JSON/SSE/CLI share one millisecond deadline (`core/deadline.py`, `app/query_boundary.py`) before
admission/setup; `timeout_ms` only shortens the configured cap (default 60s). SSE emits admission
progress (`thinking:accepted`) before slow setup and advances the iterator in a bounded worker
bridge (`api/sse_bridge.py`) with `X-Query-Id`, event IDs, heartbeats, and cancellation accounting;
it has no durable replay and previously delivered progress cannot be recalled. Disconnects stop
new calls; late provider receipts settle against the original query. Convert-to-Deep creates a new
deep query with `source_query_id` plus a durable `Idempotency-Key` (`app/conversion.py`); source
access is tenant-scoped and evidence is revalidated against current visibility.

Document operations ship as **5a, serialized per document** (KB-scoped via `ScopedDocOpsStore`):
retained originals, async parse opt-in, chunk revisions/editing/enable-disable, visibility
generations and fenced leases. Query/review/cache release paths use authoritative current
visibility. **5b concurrent stages are deferred**. The shared Knowledge UI has document/chunk
editing and a read-only retrieval tester (`POST /v1/retrieval/test`); offline hash embeddings are
unavailable as semantic diagnostics. See `docs/ops/RUNBOOK.md` for schema-v2 migration, recovery
and retention.

Public evaluation uses `python -m agentic_graphrag.eval.public --manifest ... COMMAND`, separate
locked external environments and isolated corpora. Only tiny fixture contracts run offline; the
public spike/pilot/final and live SLO acceptance are **Not Executed**. Do not enable the register
by default before B-10. Commands and remaining pins are in `evals/public/README.md`; routing drafts
are not human labels.

### Knowledge pipeline (`knowledge/`)

`ingest.py` (docs → chunks) → `extraction.py` (facade over `extract_core`/`extract_pipeline`/`extract_chunk`; per-chunk LLM extraction with a **resume journal, retry, and quarantine** for failures) → `schema_check.py` (validates against `configs/schema/domain_v0.yaml` + confidence threshold; **non-conforming triples are rejected and recorded, never entering the graph**) → `resolution.py`/`resolution_merge.py` (three-tier entity disambiguation) → `graph_builder.py` (triples → graph records → `GraphStore`).

`incremental.py` handles new docs against an existing graph: extract → conflict detect → high-confidence auto-merge, low-confidence into the review queue (`knowledge/review/queue.py`). `pilot_triples.py` supplies deterministic triples for the synthetic pilot corpus so graph build and gold-case generation need no live LLM — it mirrors `scripts/generate_pilot_corpus.py` and both must be changed together. `ingest_tasks.py` is the durable upload task state machine consumed by `ingest_worker.py` (CLI wiring in `ingest_worker_cli.py` + `worker_wiring.py`); chunk state and document identity live in FileDocStore SQLite. `reconcile`, `reindex` and `migrate-doc-ids` require `--tenant`; see the RUNBOOK.

Knowledge bases choose `schema` or `open`; open extraction/description/semantic resolution are in
`knowledge/open_*`, and open planning must never use domain rule planning. `review_policy=required`
is Schema-only and stages facts until approval; Open mode rejects that policy. Pending Schema review
recovery replays persisted approvals before restoring indexing completion and publishing.
Generation writes/recovery and SQLite change journals publish complete
shadow snapshots with CAS; conflicts do not automatically rebase. CLI maintenance accepts `--kb`
and stable, globally unique `--operation-id` values. Full payload snapshots restore independent
read indexes; current coordination is single-host SQLite, not a multi-host shared filesystem.

Document/community summaries, Leiden and incremental invalidation live in `knowledge/communities.py`,
`community_incremental.py`, `summarizer.py` and `app/summary_*`. The ingest worker also processes
summary jobs; summary readiness is separate from document indexing. Install `summary` for Leiden.
Schema drafts require human approval and shadow promotion; Agent review automation defaults off
and requires real held-out calibration plus a low-risk allowlist. Runbook: `docs/ops/GRAPH_PLATFORM.md`.

API/CLI ingestion shares the `core/ports/parsing.py` document parser port, implemented in `knowledge/parsers/` (sniff → encoding → text/html → html_markdown; `mineru.py` for PDF/Office/scans, disabled by default per `knowledge.parsing.mineru`). `knowledge/chunking.py` emits heading-aware Markdown chunks with breadcrumbs and metadata (`chunk_splitting.py`/`markdown_sections.py`/`markdown_tables.py`), using token budgets that include the prefix. `knowledge.chunk_size_tokens` / `chunk_overlap_tokens` replace the old character settings; the default cl100k_base vocabulary is bundled for offline use. Durable ingest: `resumable_upload.py` (bounded upload sessions, 5 MiB parts, 24 h expiry) → `ingest_tasks.py` → `index_pipeline.py` (batch embeddings with retry, UUID/version/hash dedupe, SQLite chunk checkpoints, `index_recovery.py` partial reconcile, `index_reindex.py` resumable model reindex). Contract and operations: ADR-009 and RUNBOOK §6.1.

### API surface

All routers are `prefix="/v1"`. `AuthRateLimitMiddleware` (`api/auth.py`) wraps everything; role checks are per-route via `Depends(require_role(...))` from `api/rbac.py`; responses go through the shared success/error envelope (`api/envelope.py`, `api/errors.py`).

- **query.py**: `POST /v1/query`, `POST /v1/query/stream` (SSE)
- **retrieval.py**: `POST /v1/search`, `GET /v1/evidence/{id}`, `GET /v1/audit/searches/{id}`
- **knowledge_bases.py / summaries.py / schemas.py**: scoped configuration, summary jobs/retries, human-approved Schema drafts and generation rollback
- **model_profiles.py / review_advice.py**: model catalog/drafts/tests/publication, review suggestions and calibration
- **knowledge.py**: `POST /v1/docs`, `GET /v1/ingest-tasks/{id}`, `GET /v1/review-queue`, `POST /v1/review-queue/{id}/decision` (admin/operator); `GET /v1/audit/queries/{id}`, `POST /v1/feedback`, `GET /v1/metrics` (admin). Upload validation/batch logic lives in `knowledge_upload.py`.
- **document_routes.py** (mounted under the knowledge router; admin/operator): `DELETE /v1/documents/{doc_id}`; resumable upload sessions `POST /v1/uploads/init`, `GET /v1/uploads/{upload_id}`, `PUT /v1/uploads/{upload_id}/parts/{number}`, `POST /v1/uploads/{upload_id}/complete`.
- **workspace.py**: `identity_router` serves `GET /v1/me` (identity + role capabilities); `GET /v1/ingest-tasks` is tenant-scoped and paginated; `GET /v1/graph/entities` supports search, type filtering, and pagination (browse helpers in `knowledge_graph_browse.py`, fallback task cache in `workspace_tasks.py`).
- **admin.py** (all admin-only): `GET /v1/traces/{id}`, `GET /v1/budget/snapshot`, `GET /v1/audit-events`
- **app.py**: `GET /healthz`, `GET /metrics-prom` (Prometheus text), `GET /web` (Vue workspace)

`QueryService` is split across `app/query_service.py`, `wiring.py`, `query_run.py`, `query_stream.py`, `query_agent.py`, and `telemetry.py`. The old `api/service*.py` paths are compatibility aliases.

Exported contracts are `configs/contracts/openapi-v1.json` and `sse-v1.schema.json`;
`python scripts/export_api_contracts.py --check --base-ref <base>` detects drift/breakage.
If the base predates exports, compatibility comparison is skipped (drift checking still runs).
`sdk/python` and `integrations/mcp` are independently locked packages; run their setup scripts,
lint/mypy/tests and `uv run --locked uv build --no-sources`. The core `contracts` extra only supports
combined API/SDK/official MCP tests. Real providers and Claude/Cursor acceptance remain outstanding.

### Config

`config.py` merges `configs/default.yaml` (`AppConfig`, tunables; `tenants:` per-tenant limits and `retention:` periods live in `config_enterprise.py` models, `indexing:` upload/embedding limits in `config_ingest.py`) with `.env` (`Settings`, secrets/endpoints via pydantic-settings); env overrides YAML. Repo root is auto-discovered (`AGENTIC_GRAPHRAG_ROOT` to override), and all data paths resolve against it via `resolve_path()` regardless of cwd. LLM prompts are markdown files in `configs/prompts/` loaded by `load_prompt(name)`.

`AGR_*` switches are read from `os.environ` directly (not `.env`) and are the **only** sanctioned direct-environ reads — new settings belong in `AppConfig` or `Settings`: `AGR_PROFILE`, `AGR_ALLOW_LLM`, `AGR_USE_LIVE_STORES` (legacy → `live`), `AGR_REQUIRE_AUTH`, `AGR_API_KEYS=tenant:key:role,...` (roles admin/operator/reader; bare `tenant:key` parses as reader), `AGR_RATE_LIMIT_QPS`, `AGR_RATE_LIMIT_CONCURRENT`, `AGR_TRUST_X_USER_ID` (default off — `X-User-Id` is not budget identity), `AGR_RERANK`, `AGR_CRITIC_MODE`, `AGR_LOG_LEVEL/FILE`, `AGR_REDACTION_ENABLED/PATTERNS`, `AGR_OTEL_ENABLED/ENDPOINT/SAMPLE_RATE`, `AGR_API_HOST/PORT/RELOAD`, `AGR_INGEST_INLINE`, `AGR_INGEST_POLL_SECONDS`, `AGR_RUNTIME_DIR` (redirects runtime sinks; used by tests and `scripts/online_eval.py`); the Web app's `AGR_WEB_*`/`AGR_DATABASE_URL`/`AGR_DEMO_PASSWORD` are read by `WebSettings` from `.env`.

### Enterprise layer

Observability lives in `observability/`: `logging_setup.py` (JSON logs + request/query/tenant/user contextvars), `metrics.py` (query-level metric collection; Prometheus text is rendered by `prometheus_metrics_text()` in `api/routes/admin.py`), `degradation.py`, `otel_bridge.py` (optional OTel via `.[otel]` extra; coverage-omitted). Security audit events and PII redaction now live in `governance/audit_events.py` / `governance/redaction.py` (the old `observability.*` paths remain aliases). **Every swallowed dependency failure goes through `observability/degradation.py::record_degradation(component, reason, exc, health=…)`** — one structured WARNING, one `agr_degradation_total{component,reason}` increment, one OTel span event, and a mark on the run's `ChannelHealth` (`degradation_guard` is the re-raise form). The query response therefore carries `degraded_channels` + `low_confidence` (threshold set by `degradation.low_confidence_channels` in `configs/default.yaml`), and the SSE stream emits a `degraded` frame before `answer`. Inventory and residual gaps: `docs/reviews/DEGRADATION_AUDIT.md`. `tenant_id` threads from `Principal` through all store protocols, retrievers, and the agent loop. API uploads accept Markdown/text/HTML with encoding detection and optional MinerU formats (configurable defaults: 50 MiB per file, 100 files per batch; resumable sessions up to 500 MiB). `AGR_INGEST_INLINE=1` starts a worker that shares the API's stores and performs indexing, graph extraction and conflict review; it is the local offline workflow. The standalone worker (`knowledge/ingest_worker_cli.py`) wires a `GraphIngestor`, so it also runs extraction into the graph; under the offline profile its graph and indexes are process-local and not visible to the API process. Operations procedures: `docs/ops/RUNBOOK.md`; Web usage: `docs/product/WEBAPP_GUIDE.md`.

### Evaluation

Datasets live in `evals/datasets/*.jsonl` (poc, dev/heldout/guardrail splits via `eval/split_sets.py`, g2_* generated gold sets, `paraphrase*.jsonl` robustness sets, `probe_*` unseen-form/true-negative sets; spec in `ANNOTATION_SPEC.md`). Gold cases are generated deterministically from templates (`eval/gold_gen.py` + `eval/gold_templates/`) by walking the graph — no LLM. `run-cases` writes `reports/*.jsonl` + accuracy JSON; `run-baseline` (`eval/baseline_rag.py`) runs the pure-vector RAG baseline on the same cases with the same scoring helpers for a fair delta; `badcase` does attribution. `eval-paraphrase` (`eval/paraphrase.py`) scores paraphrase robustness — results in `reports/paraphrase_robustness.md`; rerank experiments run via `scripts/rerank_eval.py` (`reports/rerank_eval.md`). CI floors: POC 30/31, G2 196/200, probes 52/54 + 19/20, gold audit clean (`--max-flagged 0`). Metrics (`eval/metrics.py`, `metrics_evidence.py`): accuracy, evidence recall, latency, cost, fabrication rate.

## Conventions

- **Engineering rules are consolidated in [plan/engineering/rules.md](plan/engineering/rules.md)** with their enforcement mechanism (CI / gate script / review); [Spec.md](Spec.md) defines the system architecture, runtime, interface, and security constraints. Ordinary `/v1/*` JSON responses use the envelope; SSE uses event payloads. Query audit writes log failures without blocking answers, so response success alone does not prove audit persistence.
- **Architecture boundaries (review-enforced, `rules.md` §6).** LangGraph is confined to `agent/` at a pinned version; do **not** introduce LangChain retrieval/chain abstractions — retrieval and LLM calls go through this repo's `retrieval/` and `llm/` interfaces (ADR-005). Graph nodes are "state in → state out" so unit tests never need the LangGraph runtime. New features must run under `--no-llm` + in-memory backends or explicitly declare themselves live-only; never pull an online dependency into the CI path.
- **Changing a technology choice requires a new ADR in `plan/engineering/tech-stack.md` first** (ADR-001…009 live there), then code.
- **Hard code metrics are enforced by `scripts/check_code_metrics.py`** (same limits as the table above). This is why modules are deliberately split (`loop` / `loop_handlers` / `loop_runtime`, `executor` / `executor_plan` / `executor_dispatch`, `service` / `service_helpers` / `service_query`). New modules target ~200–400 lines; put constants in module-level named constants, not inline literals.
- **Coverage omit list in `pyproject.toml` is intentional** (CLI glue, `stores/neo4j_store.py`, live LLM client, `generation/answer.py`, offline heuristic `rules_*.py`, `otel_bridge.py`). If you add code to an omitted module, either cover it or keep the omission justified; don't silently expand the list.
- **Web workspace (`web/`)**: zero-build — no npm, no bundler; Vue 3 ESM runtime only, vendored-first and pinned (ADR-006, mirrored in `docs/ops/EXTERNAL_RUNTIMES.md`). Dynamic text goes through mustache or `textContent`; `v-html` and `.innerHTML` are forbidden. JS/CSS/HTML obey the same size and complexity limits as Python (review-enforced — the metrics script only scans Python). SSE consumers must handle every event type (names in `contracts.js` `StreamEvent`: `cache_hit/triage/thinking/sub_question/hop_done/degraded/answer/error`) and silently ignore unknown ones; SSE is true incremental via LangGraph `stream(updates)` (canonical modules `agent/pipeline.py` + `app/query_stream.py`; event mapping `agent/loop_stream_events.py` + `app/stream_events.py`). DOM/module changes must update the structure and injection-safety assertions in `tests/unit/test_web_claude_ui.py`. UI copy lives in `web/static/js/i18n.js` (Chinese first; views import `text`; the product app uses `i18n_product.js`). Backend gaps are gated by `FeatureFlag` in `contracts.js` (all `false`; contracts in `plan/workstreams/api-and-ui.md` §2.8) — never call a `ProposedEndpoint` while its flag is off. The UI is the 「推理笔记本」 shell (`docs/design/UI_DESIGN.md` §10, built from `Prompt.md`): `app.js` + `shell/*` (top bar, notebook column, inspector, palette; inspector state is module-level in `shell/use_inspector.js`), the question page is `views/chat.js` + `chat/*` (pure helpers `hoprail.js`/`pages.js`/`presenters.js`, composables, template fragments), the ingest wizard is `js/knowledge/ingest_wizard.js`, admin views are `admin/*` (graph, knowledge, ops, review), persisted state is `store/*`, themes in `theme.js` + `css/tokens.css`. Stylesheets: tokens · base · shell · notebook · inspector · wizard · admin · responsive (each ≤300 lines), plus product · settings · identity-shell for the standalone product app. The multi-tenant app is a second entry (`web/application.html` + `js/product/*`, `vue-router` vendored) served by `agr-webapp`; `agr-api` serves the console at `web/index.html`. Icons are the vendored Lucide subset (`web/static/vendor/lucide-icons.js`, names in `web/static/js/icons.js`, regenerated by `scripts/build_lucide_icons.mjs` from `lucide-static` 1.65.0; only the brand `mark` is hand-drawn). Motion follows the reference demo's vocabulary (`enter-note` / `enter-node` / `panel-in` / `breathe` / `spin`, hop nodes cascading at `--t-stagger`) and collapses to opacity under `prefers-reduced-motion`. `tests/unit/test_web_wizard_ui.py` runs the pure chat modules under Node; design gates: `node .claude/skills/design-taste-frontend/scripts/lint.mjs --app web/` and `inspect.mjs --app` on the live app (`.taste-skill/drive.mjs` walks the interactive states; see `docs/EXTERNAL_RUNTIMES.md` for the headless Chromium env).
- Ruff: line length 100, target py312, rules `E,F,I,UP,B`. Tests: pytest with `asyncio_mode = "auto"`.
- Some environments here have no Docker: Neo4j runs from a tarball under `/tmp` with a Temurin 17 `JAVA_HOME` (see `docs/ops/EXTERNAL_RUNTIMES.md`), and the LLM gateway is prone to 403s — prefer offline paths unless the task requires live backends.
