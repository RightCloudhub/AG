# Implementation plan: tiered latency, public benchmarks, and knowledge operations

**Version:** V1.2 · 2026-11-04 (plan review: missing tasks, cost ceiling, earlier benchmark spike)

**Status:** Query, document release 5a, shared UI and public-runner implementation delivered; offline/browser verification recorded. Public/live/human acceptance is **Pending / Not Executed**; concurrent release 5b is deferred.

**Execution record:** [TRIAGE_BENCH_OPS.md](../../docs/reviews/TRIAGE_BENCH_OPS.md). The user authorized code completion while leaving public head-to-head tests Not Executed. C/L/K/R/U checkmarks below record implementation and offline verification, not production acceptance. B-series boxes retain the complete public experiment gate; their converters, adapters, accounting, operator and report code are implemented. L-10 still needs independent labels and the target class counts; K-06 is complete for 5a only.

| Delivered | Pending acceptance |
| --- | --- |
| C-01…05; L-01…09 and L-11; K-01…05 plus 5a recovery/retention; R-01…03; U-01…04 | Live latency, labelled routing correctness, two-human review and real backend deployment |
| B-01…12 runner/converters/six adapters/scoring/cost ceilings/promotion code; pinned source/scorer/corpus/final IDs and external environment locks | Independent dev data/licenses, live environment/model/price/hardware/ceiling pins, spike/pilot/final execution and B-10 decision |
| Draft routing dev/heldout and offline load tools | L-10 ≥300 per split and ≥60 per class; agreement/adjudication; formal freeze |
| Serialized fenced document mutation release 5a | Concurrent stage release 5b, explicitly deferred |

**Scope:** Query routing and streaming, six public benchmark arms, document/chunk operations,
and retrieval diagnostics in both Web entry points.

Fast Answer is a preference: complex questions and weak evidence automatically switch to
Deep Reasoning. This behavior was confirmed by the user. The default-engine decision for the
requirement register will follow the public evaluation.

**Decision confirmed by the user (2026-11-04).** The goal routes multi-hop questions to the
requirement register; this plan keeps the register opt-in (classic agentic as the live deep engine)
until the B-10 promotion gate passes, because the goal also asks the public evaluation to decide
whether the register can become the default.

## 1. Starting point

| Area | Existing foundation | Work needed |
| --- | --- | --- |
| Routing | [pipeline.py](../../src/agentic_graphrag/agent/pipeline.py), [triage.py](../../src/agentic_graphrag/agent/triage.py): chit-chat short-circuit, fast/agentic routing, evidence-carrying escalation | Explicit tier preference, conservative routing, shared deadlines and measured escalation |
| Fast retrieval | [fast_path.py](../../src/agentic_graphrag/agent/fast_path.py), [executor_plan.py](../../src/agentic_graphrag/agent/executor_plan.py), [fusion.py](../../src/agentic_graphrag/retrieval/fusion.py) | Guarantee vector + BM25 + rerank; current heuristic tool selection can choose graph, and rerank defaults to none |
| Deep reasoning | [register_runtime.py](../../src/agentic_graphrag/agent/register_runtime.py), [requirement-register design](../../docs/design/REQUIREMENT_REGISTER.md) | Select the engine per request; evaluate before promoting the register to the live deep default |
| Streaming/metrics | [query.py](../../src/agentic_graphrag/api/routes/query.py), [query_stream.py](../../src/agentic_graphrag/app/query_stream.py), [metrics.py](../../src/agentic_graphrag/observability/metrics.py) | First event before slow work, nonblocking iterator advancement, cancellation, tier percentiles and correctness labels |
| Documents/chunks | [document_lifecycle.py](../../src/agentic_graphrag/knowledge/document_lifecycle.py), [document_chunks.py](../../src/agentic_graphrag/stores/document_chunks.py), [index_pipeline.py](../../src/agentic_graphrag/knowledge/index_pipeline.py) | Read projections, original-source retention, reparse, chunk revisions and mutations across all indexes |
| Knowledge UI | [knowledge.js](../../web/static/js/admin/knowledge.js), shared by [product/router.js](../../web/static/js/product/router.js) | Replace the task-only inventory with document operations; add a retrieval tester |
| Evaluation | [baseline_rag.py](../../src/agentic_graphrag/eval/baseline_rag.py), [search_drift.py](../../src/agentic_graphrag/eval/search_drift.py), [stats.py](../../src/agentic_graphrag/eval/stats.py) | Public adapters, protocol scoring, canonical evidence mapping, isolated external baselines and reproducible reports |

The requirement register and `ToolRegistry` are separate components. The former guides deep
reasoning; the latter already dispatches all tools. Register execution currently requires an
explicitly enabled real LLM. `--no-llm` must retain the deterministic existing agentic path.

Review baseline defects (increment 0, §6; now fixed and covered by regression tests):
`post_query_stream` in [query.py](../../src/agentic_graphrag/api/routes/query.py) advances the
synchronous pipeline iterator inside an async generator on the event loop; `asyncio.sleep(0)` only
yields between frames, so each blocking hop stalls every other request and `/healthz` (L-05).
Both [query_run.py](../../src/agentic_graphrag/app/query_run.py) and
[query_stream.py](../../src/agentic_graphrag/app/query_stream.py) round `timeout_ms` up to whole
seconds, and the override can exceed the configured `guardrails.query_timeout_seconds` (L-06).

Documentation synchronization completed for the following design differences: older plans describe fast retrieval
as vector-only, the first SSE frame as `triage`, and AC-4 as an overall 8-second target.
The new contract is hybrid fast retrieval, an immediate progress frame, and separate tier targets.
Update PRD, API/orchestration/evaluation workstreams, RUNBOOK and UI contracts in the relevant PRs.

## 2. Shared contracts and boundaries

- [x] **C-01 — Query policy.** Add optional `mode: auto | fast | deep` and `source_query_id`
  to [app/contracts.py](../../src/agentic_graphrag/app/contracts.py) and thread them through
  `QueryApp`, HTTP/SSE, CLI options and `QueryOptions`. Omitted mode preserves existing client
  behavior; `auto` follows configured triage, while the UI explicitly sends `fast` or `deep`.
  Retain `force_agentic` for compatibility; map it to forced deep execution when mode is omitted,
  and reject contradictory explicit preferences. Chit-chat and input screening remain first.
- [x] **C-02 — Execution identity.** Keep existing route wire values. Add typed metadata for
  `requested_mode`, `initial_route`, `final_route`, `engine`, `escalation_reason`, policy version,
  phase/total elapsed time and cache state. Distinguish classic agentic, requirement-register,
  offline agentic and direct execution. Each query has one ID, monotonic clock, deadline and
  budget settlement; explicit conversion creates a new linked query. Cache hits also receive a
  fresh query ID, current caller metadata and current-request cost/timing; record the cached origin
  separately and never replay its request identity or historical usage as new spend.
- [x] **C-03 — Evidence provenance.** Preserve `Candidate` as the retrieval contract. Add or
  retain document UUID/version, chunk ID/revision, breadcrumb and canonical source passage IDs
  through channel wrapping, fusion, graph supports and citation binding. Historical audit evidence
  remains a snapshot; reuse in a new query requires current tenant ownership and index visibility.
- [x] **C-04 — Index visibility.** Define authoritative checks for enabled chunks, current
  revisions, document lifecycle intents and index generations. Retrieval, graph expansion, cached
  answers and review writeback must obey them. Publish the tenant's index-version change on a
  mutation intent and completed stage updates. Persist tenant generations in the shared doc/task
  store and refresh them before cache reads/retrieval; current `IndexVersion` and event-bus updates
  are process-local and cannot alone invalidate another API process. Cache identity includes tenant,
  index version, effective query policy/engine, model and prompt/configuration versions. Revalidate
  evidence before synthesis and final release. If a generation changes during retrieval/generation,
  discard stale evidence and refresh within the original budget, or return a partial/no-answer result.
  Publish cache entries only for the generation actually validated; never tag an old result with a
  newly read generation. The final visibility check defines release ordering against mutations;
  already released historical answers remain snapshots.
- [x] **C-05 — Configuration.** Put tier policies in `AppConfig`/`configs/default.yaml`, public
  experiment settings in `configs/benchmarks/`, and prompts in `configs/prompts/`. Preserve the
  profile capability matrix, lazy live imports, existing store ports and zero-build Vue runtime.
  External benchmark packages live in separate locked environments. Record any changed technology
  choice in an ADR before implementing it. Resolve engine/policy into an immutable per-request
  configuration; do not toggle a shared `AppConfig` while concurrent requests or benchmark arms run.

The mode resolver must implement this table identically for HTTP, SSE and CLI after input screening:

| `mode` | `force_agentic` | Effective policy |
| --- | --- | --- |
| Omitted | false | Preserve configured `enable_triage`; disabled triage executes deep |
| Omitted | true | Force deep (legacy compatibility) |
| `auto` | false | Follow configured `enable_triage`, as above |
| `fast` | false | Enable conservative tier routing even when the legacy triage default is off; escalation remains allowed |
| `deep` | false or true | Force deep |
| `auto` or `fast` | true | Reject with 422 for contradictory explicit preferences |

All deep choices use the same opt-in register policy from §3.1. Public query mode never selects a
different provider or mutates the configured register flag; benchmark arm selection is trusted runner
configuration. Validate `source_query_id` only with explicit `mode=deep` (§3.3).

## 3. Tiered latency

### 3.1 Execution behavior

| Input/preference | Execution | Completion behavior |
| --- | --- | --- |
| Chit-chat, either preference | Direct answer | Zero retrieval and graph/model calls for existing deterministic greeting/capability rules |
| Fast Answer, confidently single-hop | Parallel vector + BM25 → RRF → configured reranker → one synthesis attempt | Release only after existing evidence/citation validation succeeds |
| Fast Answer, multi-hop/uncertain | Deep reasoning | Show that the tier changed and begin requirement tracking when the live register is enabled |
| Fast attempt with weak evidence, invalid claims or exhausted fast work budget | Automatic deep escalation | Carry valid evidence and spent cost forward; preserve the original request deadline |
| Deep Reasoning | Forced deep execution after chit-chat/input screening | Enabled live register → register; live LLM with register disabled → classic agentic; no LLM → deterministic offline agentic |

Keep register opt-in while implementing and validating it. The final rollout configuration will
make multi-hop route to the register after the promotion gate in §4.5 passes. Mode selection never
enables an LLM provider or changes a storage profile by itself. Automatic escalation uses the same
three-way engine selection and labels the actual engine accurately.

- [x] **L-01 — Fast policy.** Add a dedicated retrieval specification instead of relying on
  heuristic agent tool selection. Reuse production channel execution, RRF and reranker interfaces.
  Offline fixtures use the deterministic lexical reranker; the live fast policy pins its actual
  reranker/model. Report unavailable channels and rerank fallback accurately.
- [x] **L-02 — Single-pass composition.** Introduce a fast composition policy in
  [generation/answer.py](../../src/agentic_graphrag/generation/answer.py). Existing structured-output
  retry and citation regeneration can add synthesis passes. Allow one synthesis attempt, retain
  citation/entailment checks, and escalate on failed validation. Meter validation calls separately
  and include their time/tokens in fast latency and cost.
- [x] **L-03 — Bounded routing.** Use deterministic rules first, with an optional time-bounded
  light classifier for ambiguity. Route uncertain classifications conservatively to deep. Record
  the decision reason, classifier/rule version and confidence; tune thresholds only on dev labels.
  Keep chit-chat/input screening ahead of expensive per-query retrieval dependency setup in the
  shared query flow.

### 3.2 Streaming, deadlines and accounting

The fast target is **P95 < 8,000 ms**. Deep execution has a **30–60 second work envelope**, with
a proposed default total deadline of **60,000 ms** and no artificial minimum delay. Every admitted
deep SSE request must deliver its first progress event **within 2,000 ms**. Apply the early event
to all streaming queries so routing latency cannot delay feedback.

- [x] **L-04 — First progress.** Emit a truthful `thinking` routing/admission frame immediately
  after schema/auth/admission and before per-query entity discovery, cache lookup, executor setup
  or optional LLM triage. Emit the actual `triage` decision afterward. Extend client stage handling
  and update tests/docs that currently assume `triage` is first. Transport heartbeats do not count
  as progress. Configure SSE flush/proxy behavior and verify socket delivery.
- [x] **L-05 — Async bridge.** Advance the synchronous pipeline iterator through a bounded
  worker/async event bridge; preserve contextvars and incremental events. A blocked stream must
  not stall other queries or `/healthz`. Propagate disconnect and timeout cancellation to the
  pipeline and bounded retrieval/LLM requests. A timed-out thread alone does not cancel its work.
  Ship the nonblocking bridge first as a standalone fix (increment 0) with a regression test that
  a blocked stream leaves `/healthz` and a second query responsive; cancellation follows in
  increment 2. Contextvars set inside the generator must survive across worker-thread `next()`
  calls, so run the whole iterator in one copied context rather than per-step thread hops.
- [x] **L-06 — One deadline.** Enforce the same wall deadline for JSON and SSE. Allocate an
  initial fast soft deadline of approximately 6 seconds, with bounded classification/reranking
  inside that budget; calibrate it using live measurements. Escalation uses the remaining total
  time and tokens. Reserve finalization time for a supported partial answer or explicit no-answer
  result when evidence or budget is insufficient. Settle budgets once and stop new dependency calls
  after cancellation. Start the clock before cache/dependency work; `timeout_ms` can shorten the
  configured total cap, never extend it. Fast work and finalization must fit inside the remaining
  time even for sub-second overrides. Record actual spend even when a request fails; late provider
  usage stays attributed to its original query rather than being lost on reservation release.
  Concretely, replace the `max(1, ceil(timeout_ms / 1000))` conversion duplicated in
  `query_run.py` and `query_stream.py` with a millisecond deadline carried by `GuardrailConfig`,
  computed once as `min(timeout_ms, configured cap)`; today a 100 ms request gets 1 s and a
  600,000 ms request exceeds the 60 s default.
- [x] **L-07 — Metrics.** Extend query telemetry, tenant summaries and Prometheus histograms
  with direct/fast/deep latency, first-progress latency, escalation and outcome. Keep labels bounded;
  query IDs remain in traces. Capture fresh elapsed time on cache hits. Report cache-cold/cache-warm
  and success/error/timeout observations, requested-mode latency and initially-fast latency including
  escalations, alongside final-tier P50/P95 so rerouting cannot hide slow requests.

Measure socket/request timing from request submission through completion, including routing and
admission at the declared load. Also record backend phase timings. Freeze corpus size, concurrency,
hardware, provider/model revisions and cache state in the load manifest. Unit tests establish event
ordering and cancellation; actual server/load runs establish the latency targets.

- [x] **L-11 — Load harness.** Extend [p3_load_http.py](../../scripts/p3_load_http.py) (or a
  sibling script) to drive JSON and SSE requests per mode at a declared concurrency, record
  socket-level first-progress/total latency, and write the frozen load manifest above with the
  report. It consumes the L-10 routing set so tier mix matches labelled traffic; offline runs check
  the harness itself, live runs produce the latency acceptance in §8.

### 3.3 Routing quality and frontend

Public multi-hop datasets need a separate routing set containing independently labeled chit-chat,
single-hop and multi-hop questions. Freeze dev/held-out splits and include language variants,
ambiguous entities and insufficient-evidence cases. Forced-deep requests do not measure classifier
accuracy. Report class counts, confusion matrix, routing accuracy and confidence intervals.

- [ ] **L-10 — Routing label set.** Build `evals/datasets/routing_{dev,heldout}.jsonl` before
  L-03 thresholds are tuned. Target ≥300 questions per split, at least 60 per class, drawn from the
  demo corpus, the pilot corpus and public dev questions (never frozen final IDs). Two annotators
  label class and "answerable from one passage" independently under an
  [ANNOTATION_SPEC.md](../../evals/datasets/ANNOTATION_SPEC.md) extension; report agreement and
  adjudicate disagreements. Freeze the held-out split (hash in the manifest) before tuning starts.

| Metric | Definition |
| --- | --- |
| False-fast rate | Gold multi-hop questions initially assigned fast / gold multi-hop questions |
| Escalation recovery | Initially false-fast questions switched to deep / initially false-fast questions |
| Incorrect released-fast rate | Adjudicated incorrect final fast answers / adjudicated final fast answers |
| Harmful misrouting | Gold-deep questions released incorrectly by fast but answered correctly by matched forced-deep runs; report count and rates over all routed and initially-fast questions |

Correctness labels come from gold or reviewed samples; ordinary HTTP errors, thumbs-down feedback
and Verifier decisions are separate measurements. Unknown correctness remains unmeasured. Retain
the existing <2 percentage-point overall accuracy-loss guard for routing and predeclare any stricter
false-fast/harmful-misrouting release bounds before held-out evaluation.

- [x] **L-08 — Toggle and migration.** Replace the primary mode choice with **Fast Answer /
  Deep Reasoning** in console and product. Migrate saved `auto` to fast preference and saved
  `agentic`/`plan_confirm` to deep; keep plan-preview behavior gated separately. Update request
  mapping, command palette, JSDoc contracts, Chinese-first copy and history records. Show actual
  tier and a short reason when automatic escalation occurs.
- [x] **L-09 — Convert to Deep.** Place the action below a completed fast answer. Submit a
  new deep query with the original question and validated `source_query_id`; keep the fast answer
  visible while showing separate deep progress/result. Require a visible completed fast source and
  matching normalized question. Source access follows the existing tenant-scoped audit policy
  (`AuditStore.get_for_tenant`); do not assume it enforces user ownership. Bypass answer-cache replay
  for conversion. Server-side evidence reuse requires matching current document/chunk/index
  versions; client answer text is never evidence. Prevent
  duplicate submissions with both an in-flight UI guard and a durable idempotency key shared across
  JSON/SSE, scoped to tenant, caller and conversion. Bind the key to the source/question/policy hash
  and child query ID before execution: a changed payload returns 409, an in-progress retry returns
  409 with that child ID, and a completed retry returns the same stored result without new spend.
  An interrupted conversion is recorded as failed; it must not silently start another billed run.
  Preserve parent/child linkage in both history stores. Missing, expired and cross-tenant sources
  return the same 404; the UI can start a fresh deep request without `source_query_id`, marking its
  local association as unverified and using no source evidence. A stale but visible source may keep
  its verified linkage while retrieving fresh evidence. Audit-write failure uses the same missing
  source behavior.

## 4. Public benchmarks head-to-head

### 4.1 Protocol and corpus

- [ ] **B-01 — Pin the protocol.** Use the HippoRAG 2 evaluation protocol as the working
  recommendation, then verify its actual upstream commit, dataset files, splits, corpus scope and
  scorer before freezing. Add `configs/benchmarks/hipporag.yaml`, a typed run manifest and
  `evals/public/README.md`. This planning pass has not verified an upstream revision; record it
  explicitly in the first benchmark PR. Avoid floating upstream defaults.
- [ ] **B-02 — Freeze 3 × 1,000.** Convert HotpotQA, 2WikiMultihopQA and MuSiQue while
  preserving dataset/question IDs, answer aliases, canonical document/passage/sentence IDs and
  supporting labels. Prefer upstream's published 1,000-question subsets when available. Otherwise
  freeze a deterministic sample, publish IDs/sampling seed and label it as a protocol-aligned custom
  subset. All systems and run seeds use the same 1,000 unique questions per dataset. Tune on a
  separate dev split. Commit converters/manifests/tiny fixtures; keep large corpora and raw results
  as explicit downloaded/local artifacts with checksums and licenses.
- [ ] **B-03 — Open-domain indexing.** Add a benchmark-only extraction schema/configuration
  and relation policy. The current corporate schema and relation cues cannot represent these corpora
  faithfully. Share the frozen AG index and configuration between AG arms; preserve production
  schema rejection rules. Feed only permitted corpus text to indexing. Answers, support labels and
  dataset decompositions remain evaluator-only. Add an explicit benchmark composition helper using
  the existing store ports and `QueryApp`, with seed loading disabled and manifest-owned paths/store
  namespaces. The current `eval` profile loads demo seed triples, and ordinary profiles may load
  local indexes: setting `AGR_PROFILE=eval` or redirecting runtime logs alone does not isolate a
  public corpus. Validate prepared document/passage counts and corpus hashes before each arm runs;
  reject unexpected sources. The AG pair shares one immutable prepared index, while query journals,
  checkpoints, usage and caches are isolated per arm/dataset/run. Never clear a developer or
  production store to prepare an experiment.
- [ ] **B-04 — Evidence alignment.** Map every adapter's retrieved/final-context/cited evidence
  to canonical passage IDs, including graph provenance. Use deterministic source mappings first;
  audit fuzzy alignment fallback. Report alignment coverage, missing/ambiguous mappings and
  unmeasurable recall explicitly. Preserve supporting sentence labels for the upstream scorer.

### 4.2 Six required arms

| System | Fixed behavior |
| --- | --- |
| Pure vector | Canonical passage corpus, vector top-K, single-pass generation |
| Vector + rerank | Same vector candidates and generator, pinned reranker before generation |
| LightRAG | Pinned external revision/environment; one declared native query mode/configuration |
| HippoRAG 2 | Pinned upstream implementation and declared native configuration |
| AG single-tier | Force existing full agentic loop for every question, register disabled |
| AG registry | Force full deep loop, register enabled; all other AG settings identical |

Define AG single-tier as the classic agentic loop so the paired AG experiment isolates the register.
Evaluate the production tiered router separately; retain the six-arm comparison intact.

Match the permitted corpus, question IDs, generator revision, declared context limits, available
embedding/reranker choices, concurrency and hardware. Preserve each external system's retrieval
algorithm. Publish unavoidable chunking/model/budget differences as comparability deviations.
For the AG pair, fix tools, extraction/index snapshot, embeddings, fusion/reranker, prompts outside
register functionality, hop/token/time limits and Verifier configuration; switch only register use.

### 4.3 Runner and measurement

- [ ] **B-05 — Adapter boundary.** Introduce typed `prepare`/`answer` benchmark adapters under
  `eval/`, each returning prediction/status, retrieved/context/cited source IDs, usage, timings and
  errors. Reuse internal store/retrieval ports and production `QueryApp`. Run LightRAG/HippoRAG
  adapters in isolated locked subprocess environments with machine-readable output; optional packages
  must not enter core/offline imports.
- [ ] **B-06 — Durable trials.** Write append-only results and resume by manifest hash, system,
  dataset, run seed and question ID. Validate duplicate/missing rows and exact manifest agreement
  before comparisons. Record every retry and its spend; a timeout or failed answer remains in the
  denominator. Resume completes missing trials without choosing the best attempt or mixing configs.
  Journal trial start and each attempt before dispatch. A crash after provider dispatch is an
  interrupted attempt with potentially unknown spend, not an unstarted free retry. Freeze retry
  limits, backoff and terminal-result selection in the manifest; retain all attempts and their cost.
- [ ] **B-07 — Query accounting.** Use query-scoped usage ledgers with prompt/completion tokens,
  LLM calls, query embedding/rerank usage when measurable, elapsed time, retries and terminal errors.
  Fix the existing baseline's cumulative-budget copying and existing zero-cost/zero-latency error
  rows. Corpus indexing/extraction/embedding costs are reported separately. Unknown usage is `null`
  with measurement coverage; calculate money from dated model prices supplied by the run manifest.
- [ ] **B-08 — Seeds and caches.** Use at least three run seeds, separate from the frozen dataset
  sampling seed. Forward provider seed controls when supported; otherwise report independent repeats
  and seed-control limitations. Keep the AG pair's index fixed; report index/extraction variance as a
  separate experiment if repeated. Disable cross-query answer/retrieval/completion replay caches
  for measured live trials, including native caches in external adapters. Preserve within-query
  tool deduplication and evidence memory (including `register_search.py`); these are algorithm
  behavior, not replay of an earlier trial. Keep native prepared indexes warm and record
  query-cache/warm-up policy consistently.
  Paired replay experiments may be used for debugging, with separate timing/variance reports.
  Balance or randomize system execution order in blocks to reduce provider/time-of-day drift;
  preserve the declared concurrency and warm-up policy for each measured arm.
- [ ] **B-09 — Scoring/report.** Use the pinned protocol's named answer metric and official
  scorer, with EM/F1 and optional contain-match/judge results clearly named. Keep evaluator labels
  independent of the system's Verifier. Report evidence recall at protocol cutoffs, all-retrieved
  recall, final-context recall and citation recall separately. Include per-query tokens/calls,
  P50/P95 latency, timeout/error rates and index construction time/cost.

Report every dataset and seed, macro averages, sample variance/stddev, confidence intervals and
paired AG differences. Apply McNemar separately per seed to binary correctness; use paired bootstrap
intervals for F1/recall/latency. Cluster aggregate uncertainty by question ID across seeds instead
of treating repeated trials as independent questions. Correctness claims must follow the repository's
statistical review rule. Report unconditional accuracy over all trials, selective accuracy **with coverage**,
abstention and partial-answer rates. Freeze the selection predicate/confidence thresholds on dev;
zero selected answers yields unknown selective accuracy, with zero coverage.

Selection must be defined identically for every arm, because LightRAG and HippoRAG 2 expose neither
abstention status nor a calibrated confidence. The primary selective metric therefore selects
"answered" trials with one shared, frozen abstention detector applied to every arm's final answer
text (AG's structured `partial`/no-answer status is checked against it, not substituted for it),
matching the answered/abstained split in [search_drift.py](../../src/agentic_graphrag/eval/search_drift.py).
Confidence-ranked risk–coverage curves are reported only for arms that emit a score and are labelled
as such; external arms show "not available" rather than an imputed curve.

### 4.4 Run ladder

| Run | Purpose | Scale |
| --- | --- | --- |
| Offline fixtures | Converter/scorer/adapter/accounting contract tests | Tiny vendored cases and stubs; regular CI |
| Feasibility spike (B-00) | Test open-domain extraction (B-03) and per-query cost before product work depends on the result | HotpotQA + MuSiQue, 50 dev questions each, AG classic agentic vs pure vector, one seed |
| Live smoke | Verify each system, evidence IDs and usage capture | A few dev questions per dataset/system; exclude final IDs |
| Pilot | Estimate cost, alignment, latency and configuration feasibility | 50 dev questions per dataset/system; disjoint from all frozen final IDs |
| Frozen final | Required public comparison | 3 datasets × 1,000 × 6 systems × ≥3 seeds = **≥54,000 query trials**, plus indexing; B-12 may step this down |
| Routing/load | Tier policy and latency acceptance | Independent labeled routing set and declared server workload |

The full run needs prepared corpora, working external baselines, explicit live credentials and a
quota/cost envelope estimated from the pilot. It is a separate experiment from offline CI. Freeze
the final configuration and promotion thresholds before inspecting final-set outcomes.
Validate dev/smoke/pilot versus final ID disjointness in the manifest. If an upstream release has
only the final 1,000 labeled questions, obtain a separate development split before tuning; do not
use 50 final questions as a pilot and then include them in held-out claims. Sharing the permitted
retrieval corpus is allowed; sharing held-out questions/answers for tuning is not.

- [ ] **B-00 — Feasibility spike.** Immediately after increment 1, build minimal converters and
  the benchmark composition helper for two datasets, index their dev corpora with the B-03 draft
  schema and run the spike row above. Report schema rejection rate, graph coverage of supporting
  passages, AG-vs-vector answer F1, and measured indexing and per-query tokens/latency. Exit with
  one of: continue as planned; revise the extraction schema before B-03 is frozen; or rescope §4.2.
  The spike's code is throwaway or folds into B-02/B-03/B-05; its questions stay out of final IDs.
- [ ] **B-12 — Cost ceiling and fallback scale.** Before the pilot, record a spend ceiling (money
  and provider tokens) and a provider-error abort rule (e.g. stop a block after a sustained 403/429
  rate) in the run manifest. Extrapolate final-run cost from spike/pilot ledgers, counting indexing
  for all three graph-building systems (AG, LightRAG, HippoRAG 2) separately from queries. If the
  estimate exceeds the ceiling, step down in this predeclared order and publish the chosen level:
  1. ≥3 seeds only for the AG pair and arms with stochastic generation; deterministic arms run one
     seed plus a 100-question repeat to show near-zero variance;
  2. one seed for all non-AG arms;
  3. 500 questions per dataset from the frozen 1,000, chosen by the published sampling seed.
  Never drop a dataset or an arm silently; a reduced scale is labelled in every report table.

### 4.5 Registry default decision and public claims

- [ ] **B-10 — Promotion report.** Decide whether the register should be the live deep default
  using paired accuracy, supported-answer coverage, selective risk, evidence recall, token/cost
  envelope, deep P95/first-progress targets and reviewed false-resolution cases. Require statistical
  evidence for any claimed gain. Predeclare register-specific accuracy/coverage/risk/cost bounds using
  the pilot before the final run; the existing 2 pp routing guard remains a separate criterion.
  Publish per-dataset regressions and a go/no-go decision; retain opt-in behavior until the agreed
  bounds pass.
- [ ] **B-11 — Publish reproducible results.** Add manifests, commands, environment versions,
  report tables and result artifacts to evaluation documentation. Replace headline synthetic claims
  with measured public results when available; preserve the historical 93.6% figure with its synthetic
  provenance in the changelog. A default answer retains evidence requirements and partial/no-answer
  behavior when the corpus cannot support a complete response.

## 5. Knowledge base operations

### 5.1 Backend contracts

All new endpoints below are proposed. Existing document deletion is reused. Operator/admin
authorization and tenant scope come from the authenticated principal; cross-tenant IDs return 404,
revision conflicts return 409, and mutations enter the existing audit/task machinery.

| Endpoint | Contract |
| --- | --- |
| `GET /v1/documents?query=&status=&limit=&offset=` | Typed paginated document summaries, total count and effective filters |
| `GET /v1/documents/{doc_id}` | Version/source/parse/index summary, current task and pending lifecycle operation |
| `GET /v1/documents/{doc_id}/chunks?limit=&offset=` | Ordered chunk summaries, revisions, enabled state and stage progress |
| `GET /v1/documents/{doc_id}/chunks/{chunk_id}` | Text, breadcrumb/heading path, token count, provenance and index state |
| `PATCH /v1/documents/{doc_id}/chunks/{chunk_id}` | Validated `text?`, `enabled?`, `expected_revision`; return saved revision and queued work with 202 |
| `POST /v1/documents/{doc_id}/reparse` | `expected_version`; idempotent command returns durable parsing/indexing task with 202 |
| `DELETE /v1/documents/{doc_id}` | Existing lifecycle deletion, including 503 while reconciliation is pending |
| `POST /v1/retrieval/test` | Question, bounded channel/top-K/RRF/rerank overrides and optional graph anchors; returns retrieval snapshot |

Use an `Idempotency-Key` for chunk mutation/reparse commands. Identify a command by tenant,
operation/target and key, and bind that identity to a canonical payload hash: the same key with a
different payload returns 409 rather than creating another command. Persist the saved revision,
task ID and response so retries return the original outcome, including after process restart.
Define key retention at least as long as the task/retry window; a pending command must not expire.
Existing DELETE response behavior remains compatible.

Read projections avoid decoding entire documents/embeddings to serve a list. A document summary
contains UUID, title, source, version/timestamps, parsing state, total/enabled chunk counts, and each
channel's state/counts/error/model/generation. Distinguish pending/running/partial/ready/failed,
disabled and unavailable; an offline absent embedder is never presented as a completed vector index.

### 5.2 Lifecycle work

- [x] **K-01 — Read models.** Extend the doc/chunk store port and SQLite projections, with bounded
  pagination, deterministic sorting and filters. Add additive typed API schemas and capabilities.
  Preserve existing upload response compatibility and avoid exposing embeddings or internal paths.
- [x] **K-02 — Original sources and parsing.** Normal uploads currently parse before task creation
  and persist normalized Markdown. Retain an immutable original source artifact/hash per document
  version, with an opaque tenant-scoped reference and existing upload size limits. Cover both
  `POST /v1/docs` and resumable `/v1/uploads/{id}/complete`; durably retain verified original bytes
  before completed upload parts are deleted. Add a durable parsing task stage; reserve document
  identity and expose queued/running/failed parsing. Publish
  normalized content/chunks through the existing lifecycle after successful parsing. Store source
  and normalized-content hashes separately; unchanged raw bytes may still be explicitly reparsed.
  Preserve the default synchronous upload response and parser-error semantics. Introduce explicit
  `parse_async=true` opt-in on both entry points, advertised by a capability: after validation and
  durable staging it returns 202 with reserved document IDs and a task ID, and parsing failures
  appear on that task. For a batch, stage/parse all files before accepting any replacement so a
  parser rejection still leaves current documents/indexes untouched. Pending identities belong to
  staging/read projections, not empty serving documents. When normalized-content dedup resolves to
  an existing document, return the provisional-to-canonical ID mapping on the task instead of leaving
  a dangling reserved ID. Migrate the new UI only when it understands
  parsing tasks; test both opt-in and legacy clients, including duplicate resumable completion.
- [x] **K-03 — Reparse.** Parse a staged revision from the retained source, then use journaled
  forced replacement to preserve the reserved document UUID, increment its version and rebuild
  chunks/indexes even when normalized text is unchanged. Explicit reparse bypasses `accept()` hash
  dedup. Keep pending parsing in a separate staged-operation record, outside `metadata.lifecycle`,
  which currently assumes a deletion or a fully prepared replacement. Capture document version and
  mutation generation at enqueue, then recheck them before publication. Keep the serving version
  available during staging and on parse failure; concurrent edit/delete causes a publication conflict.
  Once journaled replacement commits, old evidence is fenced and old indexes are cleared before new
  indexes rebuild: expose this retrieval gap as pending/partial. Retain historical audit/edit records.
  Reparse replaces chunk text overrides; show that consequence before submission.
  Legacy normalized-only records offer re-chunk/reindex,
  and original-format reparse requires replacing the source artifact.
- [x] **K-04 — Chunk revisions.** Add `enabled`, monotonic revision, text hash and per-stage
  generation/error/model metadata with a backward-compatible migration (`enabled=true`, revision 1
  for legacy chunks). Accept optimistic revision checks. Journal edit/disable/re-enable intent and
  schedule worker tasks. Extend existing document-version fences to chunk revisions and enabled
  state, including graph review decisions and extraction callbacks. Commit the revision/visibility
  intent, tenant generation, idempotency result and a durable pending-work record in one doc-store
  transaction. The current task queue is a separate JSONL journal, so two writes are not atomic:
  dispatch that pending-work record to the queue idempotently and reconcile it after crashes.
  A 202 means both saved state and recoverable work are durable, not merely an in-memory enqueue.
  Use the same durable dispatch mechanism for staged parsing/reparse commands from K-02/K-03.
- [x] **K-05 — All-index mutation.** Add chunk-scoped delete/upsert/provenance removal capabilities
  to vector, full-text and graph store ports and adapters. Editing automatically re-embeds, updates
  BM25 and removes/re-extracts old graph support. A graph fact supported elsewhere survives.
  Disabling hides the chunk and unsupported graph paths immediately; physical cleanup is retryable.
  Re-enabling indexes missing current stages. Authoritative visibility checks prevent stale worker,
  cache or review results from resurrecting obsolete content during backend failures. Keep logical
  chunk IDs stable within a document version, but key physical vector/BM25 records and graph support
  entries by tenant, document version, chunk revision and stage generation. Stage writes are
  immutable/idempotent for that identity; publish readiness with an atomic expected-revision check.
  A late old write or cleanup cannot overwrite/delete a newer revision. Checking the doc version
  only before an external upsert is insufficient once slow work moves outside the document lock.
  Cleanup removes only obsolete revision-scoped artifacts; preserve other current supports for the
  same fact. Translate physical IDs back to the logical/canonical evidence IDs in C-03.
- [ ] **K-06 — Recovery and retention.** Reuse lease/retry/checkpoint/reconcile mechanisms for
  edit/reparse/delete and record per-stage completion. Invalidate caches on intent and stage commits;
  use shared persisted generations to keep separate API/worker instances coherent. Move parse/embed/
  extract provider work outside the global document mutex; acquire short locks to reserve work and
  compare revisions on commits. Disabling during a blocked provider call must hide content promptly
  and reject its obsolete stage result. Distinguish saved text from index-ready text in responses.
  Extend `RetentionConfig` and pruning for raw sources, staged operations, historical revisions and
  idempotency records: existing retention covers JSONL journals, not source artifacts. Keep sources
  referenced by a current document or pending reparse; collect expired, unreferenced artifacts after
  replacement/deletion and clean abandoned staging safely. Missing legacy/pruned sources yield an
  explicit reparse-unavailable state. Add backup/migration and recovery procedures to RUNBOOK; all
  writers must understand the new revision/generation schema before mutations are enabled.

Mutations ship in two releases so the first one does not wait for the full concurrent design:

- **5a — serialized per document.** All edit/disable/reparse/delete stages for one document run
  under a single worker lease on the existing ingest task machinery. The lease carries a fencing
  token (lease generation) that every stage commit and cleanup checks, so a worker whose lease
  expired during a blocked provider call cannot publish or delete. Disable stays immediate because
  it is a visibility write (C-04), not a stage. K-01, K-02, K-03, K-04 and the K-05 store
  capabilities are required; revision-scoped physical keys are written but stage work for one
  document is never concurrent.
- **5b — concurrent stage work.** Lift the per-document serialization (parallel stages, provider
  calls fully outside locks, multiple workers per tenant) only after the K-05 revision-scoped
  physical identities, atomic readiness publication and the §8 late-write/cleanup recovery tests
  pass.

Offline demonstrations use the API's inline worker and shared in-process stores. Standalone-worker
verification requires the declared shared live/hybrid stores; no implicit backend fallback is added.
Fixture embedders/extractors establish mutation behavior without network calls or API keys.

### 5.3 Retrieval snapshots and testing UI

- [x] **R-01 — Production snapshot.** Introduce an optional immutable `RetrievalSnapshot`
  around existing channel dispatch, RRF and reranking. Capture raw lists and fused inputs before
  mutable reranking. Reuse the same functions/policies in query execution, the tester and internal
  benchmark adapters. Normal requests avoid full diagnostic serialization unless requested.
- [x] **R-02 — Diagnostic response.** Return candidate identity/provenance/breadcrumbs; each
  channel's rank, raw score, duration and health/error; RRF rank/score and individual rank
  contributions; rerank input/output ranks, separate rerank score/model and actual fallback state.
  Include effective config, index version and cache state. Use one-based displayed ranks with stable
  tie behavior. Scores from different channels keep their own meaning. Missing rerank scores remain
  unknown; RRF scores are never relabeled as rerank scores.
- [x] **R-03 — Read-only tester.** Default to fresh retrieval with bounded overrides; current
  cache entries hold only fused results. Apply tenant/profile/budget/degradation wiring and active
  revision filtering. Run no planner, critic or answer generation. Overrides affect this test only;
  report unavailable channels instead of activating services.
- [x] **U-01 — Knowledge navigation.** Add **Documents / Retrieval Testing** under Knowledge
  for operators/admins in both entry points. Retain task progress as an operational detail. Reuse
  shared view/composable/transport modules; the admin-only Ops view continues to own telemetry.
- [x] **U-02 — Document/chunk layout.** Compact search/status toolbar, paginated document table
  with parse state, chunk count, three index states, version and row actions. Selecting a document
  opens its chunk list and breadcrumb/text editor. Provide save and enable/disable controls; show
  saved/reindexing/failed stages separately. Keep delete/reparse consequences attached to the named
  document action and retain selection/scroll after refresh.
- [x] **U-03 — Retrieval layout.** Question input and Run Retrieval action above three parallel
  vector/full-text/graph result lists. Below them show RRF and rerank tables with shared candidate
  identity, separate scores and rank changes; clicking a hit opens document/chunk evidence. At desktop
  size show initial rows from every stage without large empty panels. Use channel tabs/stacking at
  narrow widths while preserving all fields and ranks.
- [x] **U-04 — States and accessibility.** Reuse the notebook shell, existing theme/type tokens,
  vendored icons and Chinese-first copy. Right-align tabular scores/counts/durations and label units.
  Include loading, empty, unavailable, partial-failure, stale, revision-conflict and permission states;
  retain old results with a freshness marker during refresh. Use text interpolation, keyboard focus,
  accessible toggle/dialog labels and live progress. Gate incomplete endpoints with new capabilities
  rather than calling undeployed paths. Existing feature flags do not cover these new APIs.

## 6. Delivery order and dependencies

| Increment | Deliverables | Dependencies |
| --- | --- | --- |
| 0. Live defects | L-05 nonblocking SSE bridge (no cancellation yet) and the L-06 millisecond deadline/cap fix | None; ships independently ahead of increment 1 |
| 1. Contracts/protocol | C-01…05; freeze benchmark source/version plan and product acceptance definitions | Repository review; first upstream protocol verification |
| 1b. Benchmark spike | B-00, B-12 ceiling drafted from spike ledgers | 1 + live credentials; result gates B-03 freeze and may rescope §4.2 before increments 4–6 commit to it |
| 2. Query execution | L-03…07, L-10 routing set, L-11 load harness; immediate progress and shared deadline/accounting | 1 (L-10 before L-03 tuning); can run alongside increment 3 |
| 3. Read operations and diagnostics | K-01, R-01…03, U-01; initial document table/tester; C-04 document visibility and shared generation implementation | 1; **separate release** — the earliest useful ops deliverable, with mutation actions hidden |
| 4. Complete tier behavior | L-01…02, L-08…09; hybrid single-pass fast, toggle/conversion and routing evaluation | 2 + shared retrieval contracts from 3 |
| 5a. Mutations, serialized | K-02…06 under per-document fenced leases (§5.2), U-02…04; retained sources, async parse opt-in, durable commands | 1 + 3; complete C-04 chunk/stage fencing before enabling mutations |
| 5b. Concurrent stage work | Lift per-document serialization after revision-scoped publication/cleanup tests pass | 5a |
| 6. Reproducible public runner | B-01…09, six adapters/scorers/reports | 1b + provenance/snapshots from 3; freeze AG implementations after 4 |
| 7a. Public acceptance/default decision | Live pilot/full comparison at the B-12 scale, query load verification, B-10…11 and documentation | 4 + 6; configured live environment/quota within the B-12 ceiling |
| 7b. Integrated product acceptance | Dual-entry Web workflows, lifecycle recovery and final default configuration | 4 + 5; public decision from 7a before default promotion |

Backend query work, document lifecycle and benchmark preparation can proceed in parallel after
contract freeze. Frontend work starts against the typed contracts and enables actions when their
APIs pass acceptance. With two backend engineers and one frontend engineer, budget roughly **6–8
weeks** for increments 0–4 plus 5a and the runner; 5b and the full benchmark run are not inside
that estimate. Full benchmark wall time depends on indexing, provider throughput and quota. Revise
the estimate after the B-00 spike and the pilot.

```mermaid
flowchart LR
  D["Live defects: SSE bridge + deadline"] --> L
  C["Contracts + protocol"] --> L["Streaming + deadlines"]
  C --> S["Benchmark spike + cost ceiling"]
  S --> B
  C --> R["Read models + retrieval snapshots"]
  L --> F["Fast/deep + conversion"]
  R --> F
  R --> K["Chunk lifecycle + reparse (5a → 5b)"]
  R --> B["Six-system benchmark runner"]
  F --> U["Shared Web flows"]
  K --> U
  F --> E["Public pilot + query load + full eval"]
  B --> E
  E --> P["Registry default decision + reports"]
  U --> T["Integrated product acceptance"]
  P --> T
```

## 7. Risks and non-goals

| Risk | Impact | Mitigation |
| --- | --- | --- |
| Open-domain extraction quality (B-03) | The AG arms mostly measure schema fit, not reasoning | B-00 spike before product work depends on the result; graph-coverage metric in the report |
| Live provider cost/quota and gateway 403/429 | Final run stalls or overruns | B-12 ceiling, abort rule and predeclared step-down; durable resumable trials (B-06) |
| External baseline setup (LightRAG, HippoRAG 2) | Arms missing or unfaithful | Pinned isolated environments; smoke runs early; deviations published, never silently dropped |
| Lifecycle concurrency (K-04…K-06) | Stale writes resurrect edited/disabled content | 5a per-document fenced leases first; 5b only after recovery tests pass |
| Register promotion pending B-10 | Deep default changes late, after UI work | Engine is a per-request policy, so promotion is configuration only |
| Routing labels scarce or ambiguous | Thresholds overfit; false-fast rate unmeasured | L-10 with two annotators and agreement; conservative route-to-deep on uncertainty |

Non-goals for this plan:

- No change of storage, LLM provider or Web runtime technology (any change still needs an ADR).
- No edits to the offline heuristic answer rules to improve public benchmark numbers; public runs
  use live LLM paths only.
- No user-level ownership model for audit records beyond the existing tenant scope.
- No public benchmark job in CI; CI runs only the tiny offline contract fixtures.
- No plan-preview (`plan_confirm`) redesign; it stays behind its separate gate.

## 8. Acceptance and verification

| Area | Required evidence |
| --- | --- |
| Live defects (increment 0) | A deliberately blocked pipeline step leaves `/healthz` and a concurrent query responsive; contextvars survive the bridge; a 100 ms `timeout_ms` is enforced in milliseconds and an override above the configured cap is clamped, for JSON and SSE |
| Fast/deep routing | Chit-chat makes zero retrieval calls; complex/uncertain questions avoid fast synthesis; fast executes both hybrid channels, configured rerank and exactly one synthesis attempt; unsupported claims escalate |
| Streaming/deadlines | A deliberately blocked classifier still follows an already-delivered progress event; another request and `/healthz` respond; disconnect/timeout stops new calls and settles once; JSON/SSE honor the same deadline including sub-second overrides and setup |
| Timing/accounting | Escalation retains original query ID, valid evidence, elapsed time and spent tokens; cache hits have fresh identity/time/cost; late usage remains attributed after timeout; live workload meets fast P95 <8s, deep envelope and first progress <2s with failures/escalations visible |
| Mode/conversion | Every mode/legacy-flag/triage-setting combination matches §2 across entry points; concurrent policies do not leak; both UIs retain linked results; JSON/SSE retries/restarts reuse one conversion result; source-question mismatch, invisible/expired audit and stale evidence follow §3.3 |
| Upload/parsing | Legacy batch/parser-error semantics remain compatible; async opt-in returns durable staged IDs/tasks; parser failure preserves serving documents; direct and resumable originals survive completion/part cleanup; duplicate completion creates one operation |
| Documents/chunks | Bounded tenant-isolated pages; channel availability is honest; edit updates vector/BM25 and removes stale graph support; disable affects every channel/path; unrelated shared facts survive; re-enable rebuilds current stages |
| Recovery | Conflicting edits/key reuse return 409; crash between durable intent and JSONL task dispatch recovers one task; late old writes/cleanup cannot overwrite/delete a newer stage; disable remains prompt during blocked indexing; separate worker/API instances refresh generations; failed/stale reparse preserves current content; unchanged-text reparse increments version |
| Visibility/retention | Mutations during retrieval/synthesis invalidate stale release/cache publication within the same deadline; all graph supports obey visibility; pruning retains current/pending source references and collects expired orphans; migration prevents incompatible writers |
| Retrieval tester | Raw/RRF/rerank stages match production functions for overlap, ties, graph supports, no hits, stale/disabled content, unavailable channels and rerank fallback; no generation calls |
| Benchmark integrity | Upstream scorer fixtures agree; corpus hashes/source allowlists exclude demo/local data; dev/pilot and final IDs are disjoint; gold remains evaluator-only; query usage excludes indexing/other trials; interrupted attempts retain known/unknown spend; complete manifests/IDs/seeds, replay isolation, within-query dedup and clustered statistics are verified |
| Routing set/load | L-10 splits frozen with hashes, inter-annotator agreement reported, held-out untouched by tuning; L-11 manifest complete and socket-level first-progress measured |
| Spike/cost | B-00 report with an explicit continue/revise/rescope decision; B-12 ceiling, abort rule and step-down level recorded before the pilot and shown in every report table |
| Reports/default gate | Six arms × three datasets × seeds, honest missing metrics, unconditional/selective accuracy with coverage, variance/CIs, paired AG result, explicit budget/SLO/default decision and reproducible artifacts |

Implementation PRs run the required Ruff lint/format, strict mypy/JSDoc, template compilation,
code-metrics and unit coverage gates. Query/retrieval/generation changes also run existing offline
POC ±triage, G2 and probe floors, gold audits and paired A/B analysis under the repository rules.
New benchmark contract tests use tiny offline fixtures; public downloads/live baseline packages
remain outside CI. Do not add tests that merely mirror a reversible UI layout change.

For changed UI flows, run the frontend skill's app lint/browser inspection and screenshot review
at 1440/768/390 px, both themes and both entry points; exercise toggle, conversion, editing, reparse,
retrieval comparisons and all failure/empty states. Reuse the established notebook brand and record
any existing-brand exceptions to the skill's generic palette rules. Include screenshots in UI PRs.

This plan itself requires repository-reference, requirement-coverage and whitespace/diff checks.
It does not establish runtime correctness, live latency or public benchmark results. Implementation evidence is recorded in [TRIAGE_BENCH_OPS.md](../../docs/reviews/TRIAGE_BENCH_OPS.md). Keep public/live/human acceptance and release 5b open in [IMPORTANT.md](../../docs/reviews/IMPORTANT.md) until their own evidence exists.
