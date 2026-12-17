# IMPORTANT — 延期工作总账

**用途：** 汇总所有**有意延期、被阻塞、未完成或明确不做**的事项，便于一眼扫完。  
**不是**路线图重写——细节仍以各阶段计划为准；本文件是债务 / 缺口总览。  
**最近汇总：** 2026-11-10

**来源：** `plan/roadmap.md`、各阶段计划、`reports/G1_review.md`、`reports/G1_to_G2_status.json`、PRD 开放问题、风险登记册、`pyproject.toml` 覆盖率 omit、代码注释。

**符号约定**

| 符号 | 含义 |
|------|------|
| 🔴 | 阻塞下一门禁 / 关键路径 |
| 🟠 | 本阶段承诺仍未关闭 |
| 🟡 | 部分完成 / 仅脚手架 / 质量口径有保留 |
| ⚪ | 排在后续阶段（未逾期） |
| ⬛ | V1 明确不做 / 仅规模化立项 |

门禁翻转、任务关闭或评审接受新延期时，更新本文件的当前状态，并将变更过程写入 [CHANGELOG](../../CHANGELOG.md)。

---

## 0. 当前态势（快照）

需求登记表默认关闭，`--no-llm` 保留确定性流程。状态不变量、实体锚与依赖调度、
独立 Verifier 配置、checkpoint/SSE 审计、部分答案与弃答配置、累计否决退休及
跨跳收敛提醒已实现。仍需真实 LLM 配对评估：HotpotQA / 2Wiki / MuSiQue 各 1000 题、
多种子方差与费用、四跳覆盖率及 Verifier 误判；关闭不变量的研究消融与无证据
“最可能答案”的引用/置信度约束仍待确定。设计见
[REQUIREMENT_REGISTER.md](../design/REQUIREMENT_REGISTER.md)。

本页只维护当前状态；历次变更、验证数字和关闭原因见
[CHANGELOG.md](../../CHANGELOG.md)。

| 项 | 状态 |
|----|------|
| G1（POC 出口） | **Conditional-Go**；过渡门禁工程 **PASS**（2026-07-20） |
| G1 → G2 门禁 | **PASS**（`reports/G1_to_G2_status.json`）— 见 closeout |
| P2-ENTRY-01 | **工程入场允许**（合成语料 + C2 live 配额 caveat） |
| 阶段二 MVP 代码 | **P0 代码 + 金标 ≥200 + dev offline 评测** 已齐；**正式 G2 效果**仍 Conditional |
| 阶段三代码 | PERF/OP/KG/AN **代码 [x]**；P3-EV **offline 脚手架**见 `scripts/p3_ev_offline.py` |
| 离线 CI | POC ≥30/31、G2 ≥196/200，probe ≥52/54 与 ≥19/20；金标审计 `--max-flagged 0` 阻塞合并 |
| AgentState | v4 对象状态、追加 reducer、复制后修改、v1/v2/v3 checkpoint 迁移及边界序列化已实现；见 [类型重构验证](TYPED_AGENT_STATE_PR.md) |
| 解析与摄取 | 统一解析端口、签名/编码校验、MinerU、token 分块、UUID/版本/hash 去重、chunk checkpoint、partial/reconcile、租户隔离删除与 reindex 已实现；线上迁移和模型切换见 [RUNBOOK](../ops/RUNBOOK.md) |
| 多智能体架构 V3 | 第一批九项修复已完成代码复核与离线配对，包含取消/畸形响应计量及熔断并发回归；[验证记录](../../CHANGELOG.md#arch-v3-batch-1)；**live 配对未做**；目标与后续批次见 [ARCH_OPTIMIZATION_V3.md](../design/ARCH_OPTIMIZATION_V3.md) |
| 仍开 | 真域签字、live fair baseline、**生产** P95≤8s、G4 灰度流程 |
| Live heldout（合成） | agentic **rescored 93.6%** / +70pp / recall 0.94；P95 **~92s**（未达 AC-4） |
| 多 Agent 集成 | 黑板 / Send 实验实现已合入；默认 live DAG 和 register 显式开关保留，multi 默认关闭。根预算、角色熔断和 v4 reset 已整合；[验证与边界](ARCH_V3_MULTI_INTEGRATION.md)，剩余缺陷见 §6 |

```bash
./scripts/g2_formal_eval.sh --with-llm
PYTHONPATH=src .venv/bin/python scripts/p3_load_http.py --n 20
# 真域：docs/ops/REAL_DOMAIN_PLAYBOOK.md · ./scripts/import_real_corpus.sh
.venv/bin/python scripts/check_code_metrics.py
# API 后端：默认 offline；AGR_ALLOW_LLM=1 仅开 LLM；AGR_USE_LIVE_STORES=1 才用 Neo4j/Qdrant
```

---

## 1. 🟡 G1 → G2 过渡 — 工程已关 / 产品 caveat 仍开

剧本：[`plan/phases/g1-to-g2-transition.md`](../../plan/phases/g1-to-g2-transition.md)  
状态：[`reports/G1_to_G2_status.json`](../../reports/G1_to_G2_status.json) · closeout

| ID | 任务 | 状态 | 说明 |
|----|------|------|------|
| **C1** | P1-GOV-01 | 工程 PASS | 合成 226 篇；**产品真域未锁** |
| **C2** | P1-EV-04 | 自动化 PASS | live 准确率 caveat（403） |
| **C3** | P1-EV-05 | pass_partial | Neo4j offline 14/20 |
| 入场 | P2-ENTRY-01 | ALLOWED | 效果门禁勿用合成 offline 冒充 |

**G1 保留项**：离线启发式 ≠ 生产 LLM；seed 抽检 ≠ 人工 LLM 审计；合成语料 ≠ 正式试点域。

---

## 2. 🟠 阶段二 MVP — 效果门禁仍 Conditional

权威：[`plan/phases/phase-2-mvp.md`](../../plan/phases/phase-2-mvp.md)

| ID | 状态 |
|----|------|
| P2-KG-04 / EV-02/05/06 | **工程关闭**（dev offline + 自动金标） |
| 人工抽检签字 / heldout 正式锁定 / live | **仍开** |
| heldout offline 脚手架 | **已补** `reports/g3_offline/`（P3-EV 脚本复用 heldout） |

### G2 门禁清单

来自 [`plan/roadmap.md`](../../plan/roadmap.md)：

- [ ] 全部 P0 需求在**真实试点条件**下实现并通过测试  
- [ ] 评测集 ≥200 条已标注；一键评测脚本端到端可用  
- [ ] Accuracy 相对 Baseline 趋势 **≥ +15pp**（为最终 +25pp 留空间）  
- [ ] 证据 Recall **≥ 75%**（最终目标 85%）

> 说明：离线 interim 对比（`reports/eval_comparison.md`）在 **20 条离线 case** 上已约 +15pp / 高 recall——**不能**当作 G2 held-out 证据。

### 阶段二「已完成但未完」

| 领域 | 已交付 | 仍延期 |
|------|--------|--------|
| P2-AG-03 Memory | typed state + `MemorySaver` checkpointer + 节点 hydrate | 磁盘 SQLite checkpointer 可选（需 `langgraph-checkpoint-sqlite`）；跨进程审计 API 仍在 P3-AN-01 |
| P2-EV-01 | Case schema + 确定性金标生成器 | ≥200 人工/精选集（EV-02） |
| P2-RT-01 图 beam | 词法 cue + beam 上限 + `blend_relation_score` 嵌入钩子 | 生产 embedder 接入（live cosine 相似度） |
| P2-KG-01 抽取管线 | journal / retry / quarantine / 溯源 | 试点语料上的 live 抽取质量；人工隔离区审核 UX |
| 覆盖率门禁 P2-ARCH-04 | fail_under 80% | 仍有模块 **omit**（见 §6） |

### 阶段二明确不做（计划原文）

- 复杂度分诊、SSE 流式、缓存/并行融合 → **阶段三**  
- 实体消歧界面、增量更新 → **阶段三**  
- 问答 Web 界面 → **阶段四**

---

## 3. 🟡 质量 / 环境替代（POC 可接受，G2/G3 须替换）

| 替代 | 用途 | 须在此前替换 |
|------|------|--------------|
| InMemoryGraphStore + seed 三元组 | 离线多跳演示 / CI | C3 Neo4j 回归 + 试点规模图 |
| `--no-llm` + 离线答案启发式 | 确定性 20 case 准确率 | C2 live Planner/Critic/Answer；生产 LLM 路径 |
| Seed 三元组「抽检」（schema 合法即 correct） | G1 抽取门禁 | 人工标注 LLM 抽取样本 ≥70% |
| 合成试点语料（`scripts/generate_pilot_corpus.py`） | 工程 C1 规模冒烟 | 产品授权真实领域 |
| Interim 6 篇 `data/raw/` | 早期 POC 叙事 | 试点重建 |
| 无 live Qdrant 的 BM25 / 进程内向量 | 本地检索测试 | 试点部署 Qdrant（+ embedding） |
| 非融合的多路候选拼接 | ~~Executor 工具选择~~ | **已关** — `retrieval/fusion.py` RRF + `Reranker` 协议 |

---

## 4. ⚪ 阶段三 — 工程优化（代码已落地；G3 效果门禁仍开）

权威：[`plan/phases/phase-3-optimization.md`](../../plan/phases/phase-3-optimization.md)  
**前提：** G2 通过（效果数字仍 Conditional）。

| 轨道 | 状态 | 说明 |
|------|------|------|
| PERF 01–07 | **代码 [x]** | 分诊/Fast Path、并行检索、RRF、缓存、SSE、压测脚手架 |
| OP 01–04 | **代码 [x]** | metrics、三级预算、trace、护栏脚本 |
| KG 01–04 | **代码 [x]** | incremental / resolution / review queue / knowledge API |
| AN 01–02 | **代码 [x]** | audit store + web 推理链展示 |
| EV 01–03 | **仍开** | held-out + live 达标 + G3 正式材料 |

**仍延期：** G3 门禁数字（AC-1/2 live held-out、生产级压测 P95）。

---

## 5. ⚪ 阶段四 / 五 — 试点与规模化

### 阶段四试点（[`phase-4-pilot.md`](../../plan/phases/phase-4-pilot.md)）

| ID | 状态 |
|----|------|
| P4-UI-01/02 | **代码 [x]** — 「推理笔记本」`/web` 工作台 + auth/rate-limit |
| P4-UI 增强 | **代码 [x]** — 内联引用角标 + 论断列表、子问题分解树、图路径 chips（P5-UI-01 后见 `web/static/js/`；非路径编辑器） |
| P4-REL-02…04 | **部分 [x]** — ops-runbook（RBAC/错误码对照/审计事件回查/告警规则示例）+ `/v1/metrics` + `/metrics-prom`；生产部署/告警落地接部署侧 |
| P4-OPS-02/03 | **代码 [x]** — feedback → review queue |
| P4-OPS-01/04、P4-AC-* | **流程/验收仍开** |

### 阶段五规模化（[`phase-5-scale.md`](../../plan/phases/phase-5-scale.md)）— 方向 + 脚手架

| ID | 状态 |
|----|------|
| P5-CAP-01…04、EXT-03 | **脚手架 [x]** — graph entities API、tools registry、confidence、Reranker Protocol、多租户预算 |
| **P5-UI-01** | **[x] 代码完成** — Vue 3 零构建重构 + 交互增强（会话历史 / 中止 / 逐 turn 反馈 / 健康点）；ADR-006 已入 tech-stack；计划见 [`plan/phases/p5-ui-01-vue-refactor.md`](../../plan/phases/p5-ui-01-vue-refactor.md) |
| **P5-UI-02** | **🟢 已交付** — 角色感知控制台（壳 + hash 路由 + 问答 / 知识运维 / 审核 / 可观测 / 图谱浏览五视图）；M0 API 前置（`GET /v1/me`、`GET /v1/ingest-tasks` 列表）已落地；管理视图位于 `js/admin/`，视觉见 UI_DESIGN §10；执行计划 [`plan/phases/p5-ui-02-console-replan.md`](../../plan/phases/p5-ui-02-console-replan.md) |
| GOV-* | **立项后**；图谱扩展统一见下方 P5-EXT-01～18 |
| **P5-ENT-01…08** | **🟢 工程完成（RPA 除外）** — ENT-01/02/03/04/05/06/08 已实现并有离线单测；ENT-07/RPA 按用户范围明确不实施；Redis/真实后端/OTLP collector/metrics 拆分门禁仍需部署或代码质量验证。 |

---

### 图谱与接入扩展（2026-11-04，工程交付，真实环境待验收）

[工作流](../../plan/workstreams/graph-platform-extension.md) 的 18 项中 14 项完成、4 项保留
验收；ADR-010～012 已采纳。实现、运行命令、指标与截图见
[交付记录](GRAPH_PLATFORM_EXTENSION.md) 和 [运行手册](../ops/GRAPH_PLATFORM.md)。
既有 G2/G3/G4 产品门禁保持原状态。

| 项目 | 状态 | 关闭证据或剩余条件 |
|---|---|---|
| 知识库级配置与隔离 | [x] | P5-EXT-02/03：默认库兼容、KB/快照、任务/缓存/审计隔离、来源撤回及恢复回归通过 |
| Schema/开放双模 | [x] | P5-EXT-06～09：自由标签 codec、语义实体/别名/合并、LLM 登记表、必审候选及可恢复写回 |
| 文档/社区摘要与 Global | [x] | P5-EXT-10～12：Leiden、map-reduce/verifier、子集覆盖、原文版本、失败/预算回归；真实生成质量另列 |
| 增量重算与 Schema 升级 | [x] | P5-EXT-13/14：持久化变更/租约/恢复、摘要复用、人审草案、影子发布和删除优先的回滚 |
| 七角色配置与管理端 | [x] | P5-EXT-04/05：目录能力校验、固定版本、保存/测试/发布/回滚；浏览器使用 loopback 探测替身 |
| REST/SSE 与取证契约 | [x] | P5-EXT-16：typed 导出、唯一终态、取消结算、审计回执、Unicode 原文分页及跨库拒绝 |
| 真实领域基线与 Prompt 质量 | [~] | P5-EXT-01：离线配对和 dev 回归通过；真实文档分离的开发/留出集、概括/误合并金标、实际模型 Prompt 回归待做 |
| Agent 复核质量 | [~] | P5-EXT-15：建议/校准/白名单/抽检机制完成；缺真实留出集人工配对证据，默认关闭自动化 |
| 指定客户端接入 | [~] | P5-EXT-17：独立安装/打包、官方 MCP 客户端的真实 stdio→SDK→HTTP→API 取证通过；Claude Desktop/Cursor 实际版本待验收 |
| 目标部署与产品验收 | [~] | P5-EXT-18：手册及本地故障演练完成；实际 provider/费用、Neo4j/Qdrant 迁移、容量/HTTP SLO 和生产部署待验收 |
| 大库快照容量 | [ ] | 完整载荷保存于本地 SQLite，读索引按 generation 恢复；测量复制、内存、启动/恢复成本与并发吞吐后决定外部快照/协调方案 |
| 后续范围 | [ ] | 跨知识库联合查询、远程 MCP、持久化 SSE 重放、嵌入式 LiteLLM、多主机协调另行立项 |

运行边界：SQLite 只支持本主机协调；CLI/task operation ID 全局唯一；CAS 冲突不自动
rebase；描述变化且无 embedder 时跳过旧语义向量，后续有模型的 reindex 重建。
普通 KB PATCH 不支持任意模式切换；关系统计随 SchemaDraft 提供，CLI 没有通用 dry-run。
Global 覆盖分母不等于合同条款的普遍性统计；模型生成的无据“所有/多数/百分比”被拒绝。
SSE 终态和重新取证检查删除，已发送的网络帧和历史客户端副本无法撤回。
这些实现差异统一列在工作流 §10，不以合成满分或 loopback 探测关闭真实环境验收。

### 分层问答、公共评测与知识运维（2026-11-04；Stage 1 集成）

[实施计划](../../plan/workstreams/triage-bench-ops.md) · [工程验证](TRIAGE_BENCH_OPS.md) ·
[公共评测操作与未执行报告](../../evals/public/README.md)。
全部代码已按语义切片合入 `feat/graphrag-integration`（保留 KB 隔离、ADR-013 本地持久化、
Arch V3/Multi、A-01 HTTP 200 计量与 B-07 HopRail 停止态），公共 head-to-head 仍标记 **Not Executed**；
快速偏好可自动升级，登记表继续 opt-in。

| 范围 | 工程状态 | 仍开 |
|---|---|---|
| SSE / deadline | [x] 有界 worker/async bridge、即时 progress、毫秒总 deadline、取消与迟到费用结算 | 真实负载下的 fast P95 <8s、deep 30–60s 预算及首进度 <2s |
| 模式与转换 | [x] hybrid + rerank 单次生成、保守升级、独立配置、持久幂等转换、双入口历史关联 | 人工答案正确性与 live 质量门禁 |
| 路由与负载工具 | [x] dev/heldout 草稿、离线路由报告、socket JSON/SSE 工具 | L-10 草稿仅 215/195 条、闲聊 6/4 条；≥300/每类≥60、独立公共 dev 补题、双人标注与仲裁/正式冻结均 Pending |
| 六系统公共 runner | [x] 六适配器、隔离环境锁、冻结/恢复、官方 scorer、证据对齐、完整/未知账单、配对统计、预算中止与降级、晋升验证 | B-00 spike / pilot / final / B-10 **Not Executed**；dev 数据、license、模型 revision、外部环境安装、价格/硬件/费用上限与晋升阈值 Pending |
| 登记表默认引擎 | 已确认保持 opt-in | 公共统计、完整成本、hashed live load 和人工误判复核通过后才可考虑晋升 |
| 文档与 chunk 运维 | [x] 5a：原文件/异步解析、reparse、revision/启停/编辑、持久命令、三索引可见性/fencing（含 KB 作用域 `ScopedDocOpsStore`）、恢复保留和双入口 UI | **5b 并发阶段延期**；真实 Neo4j/Qdrant/共享 worker 迁移与部署演练 |
| 检索测试工具 | [x] 通道/RRF/rerank 快照、独立分数、operator/admin、租户隔离、未知与失效状态；offline 向量诚实 unavailable | 实际 embedder/reranker 效果与生产校准 |

## 6. 工程债务与有意覆盖率缺口

### 初始化 / 环境（2026-11-02，[SETUP_DESIGN](../design/SETUP_DESIGN.md)）

| 项 | 状态 | 说明 | 解挂需要 |
|----|------|------|----------|
| `dev` 依赖组迁 `[dependency-groups]` | `[ ]` | 保留 `.[dev]` 可选依赖组以兼容既有文档与 `pip install -e ".[dev]"` 用法；迁移需一次性同步 README / AGENTS / CLAUDE / CI | 单独变更集，改完全部安装语句与 CI |
| 删除 `scripts/bootstrap_poc.sh` | `[ ]` | 已由 `setup.sh --with-demo-data` 调用并修复为使用 `.venv` 解释器与控制台入口，不再是死代码；职责可被 `setup.sh --with-demo-data` 完全覆盖 | 确认无人单独调用后删除 |
| devcontainer / 容器化开发环境 | `[-]` | 与「离线默认、宿主机零额外依赖」的基调冲突（见设计文档 §4） | 出现明确的「宿主机无 Python/uv」需求时重议 |

### 覆盖率 omit（`pyproject.toml` — 扩测后再移除）

| 省略路径 | 记录原因 | 延期动作 |
|----------|----------|----------|
| `cli/*`、`__main__.py` | 入口胶水 | 补薄测或保留 omit 并写清理由 |
| `stores/neo4j_store.py` | 在线适配器 | Docker 可用时做集成测（挂钩 C3） |
| `llm/provider.py` | 在线 HTTP 客户端 | 契约/mock 测；C2 下 live 冒烟 |
| `generation/answer.py` | LLM 生成路径 | live 生成测试 |
| `generation/offline_answer.py` | 大启发式；靠 agent 离线 E2E 覆盖 | 拆分后优先单测 heuristics 模块 |
| `generation/offline_heuristics/rules_*.py` | 域硬编码离线答案规则（EdgeView/dispatcher 仍计入覆盖） | demo 专用，保持 omit + 理由 |
| `observability/otel_bridge.py` | 可选 OTel live 适配器（无 SDK 时 no-op） | collector 联调时补集成验证（ENT-08） |

另延期：**分支覆盖**（`branch = false`）。

### 类型审查后的部署验证

2026-10-24 类型与契约修复的代码、离线回归与评测结果见
[TYPE_SAFETY_AUDIT.md](./TYPE_SAFETY_AUDIT.md)。未扩大覆盖率 omit。

| 项目 | 已验证 | 部署时补验 |
| --- | --- | --- |
| Neo4j 实体合并 | 托管事务调用、租户参数、端点语义与关系类型校验；内存图完整行为回归 | 真实 Neo4j 出入边、自环、租户隔离与事务回滚 |
| Qdrant 检索 | 当前 query_points 接口与租户过滤 mock 回归 | 实际 collection、索引和租户过滤 |
| SQLite 检查点 | 真实 sqlite3 连接传入 saver，构造失败关闭连接 | 安装可选 saver 后持久化、重启恢复与连接生命周期 |
| 可选 OTel | 无 SDK 离线路径可用，类型声明边界明确 | 实际 SDK/collector 联调 |
| 独立多租户 Web 身份库（2026-11-02） | SQLite 迁移、Cookie、邀请、Key、最后 admin 并发保护；业务端到端跨租户回归；浏览器双标签切换 / 退出、前置身份与历史隔离，详见 [五步实施记录](../../plan/workstreams/multitenant-webapp.md) | PostgreSQL 真实并发与连接生命周期；SMTP 部署送达 |
| 多租户索引升级（2026-11-01） | 文档 v2 原子写、BM25 分区统计、Qdrant 复合 point ID 与 Neo4j 复合 MERGE 离线契约 | 在线索引备份与按租户重建，检查旧单 ID 唯一约束；步骤见 [WEBAPP.md](../ops/WEBAPP.md) |

### 模型与检索验收

| 项 | 当前状态 | 仍需验证 |
|---|---|---|
| Cross-encoder 重排 | 池扩展、批处理/截断/重试/熔断、图策略与 run 内缓存已实现；默认 `none` | TEI / live 准确率、成本与 P95 配对验收，见 [rerank_eval.md](../../reports/rerank_eval.md) |
| Paraphrase robustness | 40 个 dev 组及 2 个图验证四跳补充组；离线结果见 [报告](../../reports/paraphrase_robustness.md) | 四个 planner xfail、重排语序/口语缺口；真实 LLM 评估 |
| 摄取与索引 | 离线 adapter 回归已覆盖恢复和租户边界 | Neo4j/Qdrant 线上验收、旧 ID 迁移和 live embedding 模型切换 |

### 在线证据修复验收（2026-11-08）

工程范围与原始运行入口见 [LIVE_EVIDENCE_OPTIMIZATION.md](LIVE_EVIDENCE_OPTIMIZATION.md)。

在线时间优化另见 [ONLINE_LATENCY_OPTIMIZATION.md](ONLINE_LATENCY_OPTIMIZATION.md)：
默认 `planned` 中间节点判断、HTTP 查询期限及跨查询连接复用已经实现，
固定源码的 dev153／POC31 完整配对评测已完成。dev 平均 22.967→19.939 秒，
减少 13.185%；复核 141→143/153，McNemar p=0.790527，不宣称准确率提升。
P95 在 dev 观测下降、在 POC 观测上升，两组区间均跨 0，尾部改善仍未确证。
初始后台重叠、额度拒绝、熔断拒绝及外部中断记录保留；正式分段结果保留全部完整
配对中的真实失败，在所有已发出调用结束后才进入下一请求。

| 项 | 状态 | 当前证据与边界 | 解挂需要 |
|---|---|---|---|
| 来源、引用及查询范围修复 | `[x]` | 修复及完整评测完成；1,416 项单测、92.47% 覆盖率；离线门禁通过；最终 POC 29/31、dev 保守复核 141/153；三道计划丢失题全部答对 | 已完成工程验证；结果及适用范围见报告 |
| 在线平均耗时优化 | `[x]` | `planned`、HTTP 期限及连接复用完成，44 个相关文件选择性暂存；完整 dev 平均减少 13.185%，相同 135 道正确题平均 22.527→19.659 秒；1,455 项单测、92.53% 覆盖率；独立暂存区导出 1,429 项通过、92.40% | 本轮实现与配对报告完成；P95 及真实领域效果另行验收 |
| P95 稳定性 | `[ ]` | dev P95 42.846→36.786 秒，差的 95% CI [−10.602,+1.137]；POC 29.902→32.078 秒，区间亦跨 0 | 同条件更大样本与真实文档留出集；不能依据点估计宣称尾部改善 |
| 在线可靠性及完整回答 | `[ ]` | 证据修复轮保留原错误与弃答记录；本轮性能候选 dev 仍有 2 次查询超时、2 次连接超时、3 次 HTTP 状态错误，另有正例弃答和名单缺项；POC 两次连接超时；所有失败计入分母 | 故障、用量与完整性校准；本轮保留自动分及状态、实体、论断复核，不代表零运行错误 |
| 关系链金标范围 | `[ ]` | `g2-open-0016` 返回有引用的间接供应链，但未覆盖单条竞争关系金标；自动评分计对，保守复核计失败 | 明确开放式问题允许的关系链及领域金标，独立更新评分；保留本次原金标和输出 |
| 离线演示 `poc-2hop-14` | `[ ]` | 更完整的就业关系检索暴露演示启发式缺项；POC 和 triage 自动评分各 30/31，仍满足门禁；live 修复不改离线规则 | 独立的离线演示缺陷复现与修复，不用于证明生产效果 |
| 自动评分完整性 | `[ ]` | 包含／重叠评分可把弃答路径或缺项答案计对；本次原始自动分与状态、实体和论断复核分别保存 | 独立评分器变更及正／负、完整／缺项回归 |
| 真实领域效果 | `[ ]` | 本次为合成 POC／pilot 图、single、真实对话模型，向量通道关闭；未覆盖运行中 Web 用户知识库 | 真实文档开发／留出集、同图同模型同缓存条件的配对质量、费用和 P95 验收 |

### 多智能体架构 V3 挂账（2026-11-04，[ARCH_OPTIMIZATION_V3](../design/ARCH_OPTIMIZATION_V3.md)）

| 项 | 状态 | 说明 | 解挂需要 |
|----|------|------|----------|
| 第一批 live 配对 | `[ ]` | live 查询上限从 20 降为配置的 16，工具规划与 embedding 开始占预算，可能更早触顶；熔断改为进程级 | 同图同题同缓存的配对评估，重点看触顶率与准确率 |
| P95 重测 | `[ ]` | 现可用 `metadata.llm_by_role` 拆解到角色；历史 ~92 s 的原始行已是 0 字节文件 | live 预算 |
| V3-01…15 | `[ ]` | 后续批次的目标与验收已定，未实现 | 按 V3 §4 顺序立项；V3-15 先写 ADR |
| 诊断未覆盖 | `[~]` | 时延、执行器、状态对账 3 个维度与原九维诊断的对抗复核因 API 限流未完成；第一批改动范围的代码复核已完成；§4 中的研究计数未被独立复现 | 补做后更新 V3 §6 |
| `agr-run-cases --direct` 未计量 | `[ ]` | LLM 未接预算，该路径 `llm_calls` 恒为 0 | 接入 tracker，或移除该遗留路径 |
| 缓存回放计费 | `[ ]` | 回放仍占调用上限与租户用量；A/B 的调用均值依赖此口径 | 决定是否单列 `cached_calls` |
| rerank 未计量 | `[ ]` | 重排 HTTP 调用不进 `BudgetTracker` | 随 V3-11 |
| OTLP `insecure=True` | `[ ]` | 无 scheme 的端点走明文；本地无 SDK 与 collector，未改动 | collector 联调时改由 scheme 决定 |
| `index_error` 原始异常文本 | `[ ]` | 保留现状：`index_pipeline` 仍把 `str(exc)` 写入文档元数据；经核对 `ChunkingError` 全部抛出点均为静态配置提示、不含文档内容，且现有测试要求用户可见 `increase knowledge.chunk_size_tokens` 提示 | 先定错误码/展示口径；若改为异常类型名，须同步稳定错误码与前端可操作提示，并调整现有测试 |

### 三分支集成后的剩余问题（2026-11-04）

本轮按用户确认范围完成独立分支集成，未作线上启用验收。
已处理默认 live 路由、子预算向根计量、模型角色共享熔断、操作阶段归因和 v4 全通道初始化；
详情与验证见 [ARCH_V3_MULTI_INTEGRATION.md](ARCH_V3_MULTI_INTEGRATION.md)。

| 审查编号 | 状态 | 剩余问题 | 解挂条件 |
|---|---|---|---|
| A-01 | `[x]` | 工作区已修：HTTP 200 非 JSON/非对象响应与网络失败分离，已完成响应结算一次调用、解析失败单列、未知 token 保留；离线替身回归通过 | 离线已关闭；live 配对另见 AC-14 / §10，当前未做 |
| A-02 | `[ ]` | 根预算未预留在途 token；并发响应仍可超过 token 阈值 | 输入/输出及 embedding 原子预留和结算 |
| B-02 / B-03 | `[ ]` | 研究者模型异常仍向外抛出；本次运行根计量保留完成用量，但节点未提交的 receipt 仍可能在新 runtime 恢复时丢失 | 错误分支输出/可用恢复入口，失败凭据持久化与幂等重放；不能把现有 ledger floor 恢复当成完整会计恢复 |
| B-04 | `[ ]` | HTTP 阶段已受入口单调期限约束，过期后 0 次请求；剩余缺口集中在 multi 入口另行起算期限、信号量排队不可取消、bootstrap/Writer 过期仍调用及 checkpoint 恢复后再发请求 | 统一截止时间与取消；禁止过期后新调用，已完成用量保留 |
| B-05 | `[ ]` | 冲突检测未按 schema 区分函数/非函数关系与时间范围，且按 head 唯一分组会漏报尾侧唯一关系（如两人同为某公司 CEO） | 合法多值事实不冲突，真实互斥事实（含尾侧唯一）可调度解决 |
| B-06 | `[ ]` | `agent.writer_reserve_tokens` 可配置（默认 8000），但同时作为 Writer 花费上限，且分配不看实际上下文；verifier 整批上下文超限仍被视作拒绝 | 分批、unavailable 与 rejected 分离、基于实际上下文分配 Writer 预算 |
| B-07 | `[~]` | 前端 token/tool/call 预算停止已映射为 stopped 并保留原因、终态；仍缺后端最终链/审计的稳定 `branch_id`/`req_id`、历史回放还原及浏览器视觉验收 | 补后端最终链与审计身份、历史回放及浏览器验收，保证 SSE/最终链/HopRail 一致 |
| D-02 / D-03 / D-06 | `[~]` | 已明示集中 update/错误隔离/原生恢复的差异；冲突状态机、no_progress、跨图续跑契约仍待落实 | 设计取舍评审与对应行为验收 |
| Live / Prompt | `[ ]` | 本轮未跑真实 LLM；原报告基线不等价，不能证明新 Prompt 和默认迁移通过 | dev Prompt 回归、原 DAG/register/multi-1/multi-3 四臂、预先定义非劣/费用/P95 门槛 |
| 离线性能 | `[~]` | 第一批 G2 200 题 5 轮交替中位数：P95 54.05 ms 对基线 54.00 ms（已回到基线），均值 39.38 ms 对 36.75 ms（仍高约 +1.75 ms/题，160 题变慢）；`custom` 流模式拆分与纯函数缓存已落地，线上 P95 改善仍未确证 | 在固定候选与约定基线、相同环境/数据/缓存下复测并满足工程性能门槛；线上效果仍需真实环境验证 |

### 产品面部分完成

| 面 | 当前状态 | 延期 |
|----|----------|------|
| `POST /v1/query` | 已有 + 鉴权/限流/SSE + RBAC 三角色（ENT-04）；答案缓存按 tenant/user/params；审计按 tenant 隔离；**数据级** tenant_id 已贯穿 stores/检索/agent（ENT-06；检索缓存键含租户，不再绕过缓存 —— BL-04） | 真实 Neo4j/Qdrant 跨租户回归 + 物理分库（P4-REL-01 运维侧） |
| 推理链 | Schema + 响应内 chain + audit store API + evidence 正文目录 | 生产抽样审计（P4-AC-02） |
| 引用/Recall | 门禁含词法支撑 + **图证据对象锚定**（neighbor 命中 tail / path 命中 ≥2 节点，BL-13）；Recall 不含 prediction 文本；`fabrication_rate` 已与运行期门禁同口径，未绑定引用另计为 `unbound_claim_rate`，在线接入批量蕴含判定 | live 蕴含模型质量验收；评测侧对象锚定复现边界；live heldout 重跑 |
| 3-hop 效果 | 计划动态 SQ 不再跳过后续节点 | **须重跑 heldout**；历史 g2_dev 3-hop 2.44% 不可作门禁证据 |
| CI | unit + coverage≥80%；omit 仍有 live 适配器 | integration/Neo4j/Qdrant job；勿用 omit 路径冒充覆盖 |
| BudgetTracker | 单次 + 租户/用户三级（`MultiLevelBudget`） | 生产告警接部署侧 |
| 图关系打分 | 词法 cue + `BeamConfig.relation_embed_sim` 接线（`layer_edges`/`GraphRetriever` 调用；无 scorer 时退回词法） | 生产 cosine embedder 实现（API 钩子已通） |
| SSE 流式 | **真·增量** — LangGraph `stream([updates,values])` → hops；`force_agentic` 仍发 triage；空 stream 失败不二次 invoke | — |
| 接入格式 | API/CLI 支持 MD/TXT/HTML 编码检测与结构化解析；PDF/Office/扫描件经显式配置的 MinerU（BL-08，默认关闭时 415） | 真实 MinerU 解析质量需部署验证；Web 选择器仍限定 MD/TXT，新增格式走 API/CLI |
| 评测集布局 | `evals/datasets/poc_cases.jsonl` | `dev` / `heldout` / `guardrail` 分集（R7） |
| LLM 判卷 | 不存在 | 结构计划中的 `evals/judge.py` |

### 离线启发式诚实项（demo 可接受；勿混入 live / 门禁）

| 项 | 位置 | 说明 | 延期动作 |
|----|------|------|----------|
| 收购/母公司 ↔ PARENT_OF 语义 | `offline_heuristics/rules_ma*.py` only | 语料无独立 ACQUIRED 边；**已从** `configs/prompts/answer.md` **撤回**（避免弱化 live AC-7 abstain） | 真域 schema 若有 ACQUIRED，再决定 live prompt 域规则 |
| `DEMO_HQ` 无条件种子 | `constants.DEMO_HQ` → `hq_from_texts` | 即便检索正文未提 Austin/Singapore，仍可产出 HQ 句；事实对 demo 正确但证据无关 | 试点域改为仅从 evidence 抽取；删 DEMO_HQ 或 require-mention |
| ZH 问 EN 答 | `rules_ma` format helpers | 中文多跳问句答案仍是英文专名串；parity 是事实级非语言级（单测期望如此） | 需要产品化 i18n 时再做语言对齐 |
| agent 层 CJK/前缀消歧 | `entity_stopwords` / `entity_mentions` | 共享 live 路径；已收紧（禁单字「何」姓误杀；前缀扩展须唯一） | 真域实体消歧 UI / 更强 NER 在阶段三+ |

### 业务逻辑完整性（BL-01…14）

BL-01…BL-14 均已实现，当前行为与边界见
[BUSINESS_LOGIC.md](../design/BUSINESS_LOGIC.md) §3–§5。
原始挂账原因与关闭记录见 [CHANGELOG](../../CHANGELOG.md#bl-ledger-closeout)。

### 前端向导改版挂账（2026-10-31，`web/`）

| 项 | 状态 | 说明 | 解挂需要 |
|----|------|------|----------|
| 计划预览 / 确认 `POST /v1/query/plan` | `[ ]` | 「先确认计划」模式降级为多跳执行并提示；向导第 4 步只提供客户端子问题草案编辑 | 后端实现 api-and-ui §2.8 契约 → 翻转 `FeatureFlag.PLAN_PREVIEW` |
| 从某一跳重跑 `POST /v1/query/{query_id}/rerun` | `[ ]` | 按钮把该跳子问题填回输入框并提示；checkpointer 已有状态，接口未暴露 | 实现契约 → `RERUN_FROM_HOP` |
| 抽取预览 `POST /v1/docs/preview` | `[ ]` | 导入向导第 2 步只显示文本片段并说明 worker 异步抽取；与 BL-01 共用抽取通路 | 实现契约 → `EXTRACTION_PREVIEW`（建议随 BL-01 立项） |
| 邻域子图 `GET /v1/graph/entities/{id}/neighbors` | `[ ]` | 子图标签页仅解析答案证据目录中的 `nbr:` / `path:` 行（持久化目录不含 `structured`，与 BL-13 同源） | 实现契约 → `GRAPH_NEIGHBORS` |
| 关系目录 `GET /v1/graph/relations` | `[ ]` | 向导关系链使用 `js/chat/wizard.js` 内镜像自 `configs/schema/domain_v0.yaml` 的静态目录，schema 变更需手工同步（漂移风险） | 实现契约 → `RELATION_CATALOG` |
| 移动端 / 响应式 | `⚠ 差异` | rules §8 与 PRD 仍列「移动端适配 V1 不做」，本次应需求落地了 <1024px 工作区抽屉与 <768px 侧栏抽屉；未做触控专项与真机验证 | 修订 PRD / rules §8（评审），或回退响应式规则 |
| 视觉令牌 | `[x]` | 「推理笔记本」靛夜 / 晨纸双主题与六跳色；令牌在 `web/static/css/tokens.css`，当前规范见 [UI_DESIGN.md](../design/UI_DESIGN.md) §10 | — |
| 向导生成问题为英文 | 诚实项 | 演示语料与离线启发式均为英文，向导按关系模板生成英文问句（可在预览步修改）；界面文案为中文 | 真域中文语料接入后再做问句语言对齐 |
| 浏览器端验证 | `[~]` | 桌面浏览器交互已验证；真机触控尚未验收 | 真机触控专项（随移动端 PRD 决议） |

### 规范 / 结构备注

- 进一步包布局（如 `knowledge/extraction/` 包、`ingest/` 包等）为可选对齐完整目录树。  
- **架构优化建议 P-A1…A5 挂账**（2026-07-23，记录见 [CHANGELOG](../../CHANGELOG.md)；`ARCHITECTURE.md` 已不含原章节，未逐项复核）：env 习语归并、魔法默认值常量化、`AGR_*` 收编 Settings（低优先）。`neo4j_store.py`、`config.py` 现为 281、275 行，已不顶格。
- **offline/live 边界：** `configs/prompts/*` 仅服务 live LLM；demo 语料假设只应落在 `generation/offline_heuristics/`（omit + 上表诚实项）。

---

## 7. PRD 开放问题（产品层仍未拍板）

来自 [`PRD.md`](../product/PRD.md) §9：

| # | 问题 | 代码当前默认 | 需要 |
|---|------|--------------|------|
| 1 | 图库：Neo4j vs NebulaGraph | tech-stack ADR 选 Neo4j；适配器已有 | 确认试点规模假设 |
| 2 | 延迟 P95 ≤8s Agentic / ≤3s Fast Path | 未压测 | 业务确认 + P3-PERF-07 |
| 3 | ≥200 条金标谁来标 | 仅 substrate + 合成生成 | 人力/流程（R6） |
| 4 | 首个真实试点领域 | 合成公司关系脚手架 | 产品锁定（R5、C1） |
| 5 | 各角色是否分级用模 | 有 Tier 枚举；生产策略未调优 | P3-PERF-05 + 预算 |

PRD 仍为**初稿待评审**；AC 数值指标需结合试点业务最终确认。

---

## 8. 活跃风险中编码的延期缓解

权威：[`plan/governance/risk-register.md`](../../plan/governance/risk-register.md)

| ID | 风险 | 仍未落地的缓解 |
|----|------|----------------|
| R5 | 试点领域/语料不定 | 产品签字关闭 C1 |
| R1 | 图谱构建成本/周期 | C1 后试点规模抽取；质量治理在 P3 |
| R2 | Agent 多轮成本失控 | 完整 FR-OP-02 三级；分诊 FR-AG-01（P3） |
| R3 | 效果提升 &lt;25pp | EV-02 后可信 held-out；EV-05/06 badcase 闭环 |
| R6 | 标注资源不足 | EV-02 排人 / 合成+复核剧本 |
| R7 | 评测过拟合 | held-out 分集 + 线上反馈（P4） |
| R8 | 路径爆炸 | beam 上限已上；大子图压测仍在 P3 |
| R9 | 真实场景编造 | 引用绑定已有基础；人工复核回路 P4-OPS-03；真实流量 AC-7 |
| R10 | 增量更新质量回退 | 整条增量路径在 P3 |
| R11 | LangGraph 依赖风险 | 版本钉死 + 回归；自研退路未实战验证 |

---

## 9. ⬛ 明确不做（V1 / PRD）

未改 PRD 前，**不要**当阶段二/三「漏项」来排：

- 开放域全网问答（仅已接入语料）  
- 多模态（图片 / 表格图像）  
- 面向终端消费者的开放注册产品（V1 面向企业内部与集成方）  
- 完整 NebulaGraph 多集群故事（规模化立项前）  
- 阶段五 P2 能力（图谱浏览 FR-KG-07、外部工具 FR-AG-08、置信度分级 FR-AN-05、学习型 re-ranker）— 试点后再立项  

---

## 10. 验收项（AC）— 证据仍延期

| AC | 目标（PRD） | 当前证据 | 延期证明 |
|----|-------------|----------|----------|
| AC-1 Accuracy | 相对向量 Baseline +≥25pp | 离线 interim 约 +15pp / 20 case | ≥200 held-out + live agentic/baseline |
| AC-2 证据 Recall | ≥85%（跳数 ≥2） | 离线 interim 约 0.96 / 20 | 同上 + 金标证据标注 |
| AC-3 审计 | 可按查询 ID 回查链 | 响应内 / run JSONL 中有 chain | 落库 + API（P3-AN-01）；生产抽样（P4） |
| AC-4 延迟 | Agentic P95 ≤8s；Fast Path ≤3s | 仅离线毫秒级 | 压测 P3-PERF-07 |
| AC-5 增量 | 更新不中断查询 | offline smoke：`reports/g3_offline/incremental_drill.json` | 生产演练签字 |
| AC-6 护栏/预算 | 硬上限 + 专项集 | 离线可配跳数/token 护栏 | P3-OP-02/04；生产告警 P4 |
| AC-7 无引用不编造 | 编造率 0 | 离线引用绑定 + 报告字段 | live LLM + 人工抽样；灰度流量 |

---

## 11. 优先下一步（建议顺序）

1. **产品真域** — 按 `docs/ops/REAL_DOMAIN_PLAYBOOK.md` 授权语料 + MANIFEST 签字（工程无法代替）。  
2. **配 `LLM_EMBEDDING_*`** — fair live baseline；消 OpenAI 401。  
3. **Live 重跑 3 道 3-hop badcase**（验证 critic_guard）或全量 `--with-llm`。  
4. **Staging P95** — `p3_load_http.py --target ...` + triage，目标 Agentic ≤8s。  
5. 人工金标抽检 + G2 材料诚实标注合成/真域。  
6. **V3 第一批 live 配对**，然后按 [V3 §4](../design/ARCH_OPTIMIZATION_V3.md) 从 V3-01 开始。

---

## 12. 索引

| 主题 | 权威文档 |
|------|----------|
| 路线图与门禁 | [`plan/roadmap.md`](../../plan/roadmap.md) |
| G1 评审 | [`reports/G1_review.md`](../../reports/G1_review.md) |
| G1→G2 剧本 | [`plan/phases/g1-to-g2-transition.md`](../../plan/phases/g1-to-g2-transition.md) |
| 阶段一…五任务 | [`plan/phases/`](../../plan/phases) |
| 风险 | [`plan/governance/risk-register.md`](../../plan/governance/risk-register.md) |
| PRD / AC / 开放问题 | [`PRD.md`](../product/PRD.md) |
| 目标目录树 | [`plan/engineering/repo-structure.md`](../../plan/engineering/repo-structure.md) |
| 架构地图 / 优化挂账 | [`docs/ARCHITECTURE.md`](../ARCHITECTURE.md) |
| 企业级管控审计 / ENT 规划 | [`docs/reviews/ENTERPRISE_READINESS.md`](./ENTERPRISE_READINESS.md) |
| 业务逻辑断链（BL-01…14） | [`docs/design/BUSINESS_LOGIC.md`](../design/BUSINESS_LOGIC.md) |
| BL 修复验证状态 | [`docs/reviews/IMPORTANT_DOCUMENTATION.md`](./IMPORTANT_DOCUMENTATION.md) |
| 门禁 JSON | [`reports/G1_to_G2_status.json`](../../reports/G1_to_G2_status.json) |
| 外部运行时（JDK/Neo4j/镜像，非 pip/npm） | [`docs/ops/EXTERNAL_RUNTIMES.md`](../ops/EXTERNAL_RUNTIMES.md) |
| 前端视觉校验（headless Chromium） | [`docs/EXTERNAL_RUNTIMES.md`](../EXTERNAL_RUNTIMES.md) |
| 降级可观测性审计（O-9，含残留缺口：审计事件丢失未计数、/healthz 探测未计数） | [`docs/reviews/DEGRADATION_AUDIT.md`](./DEGRADATION_AUDIT.md) |

---

*关闭某项时：更新当前状态与阶段清单，过程和验证结果写入 CHANGELOG；门禁 JSON / 风险状态尽量同一变更集更新。*

- 2026-11-04：multi-agent 黑板 / Send researcher 迁移已分步落地；默认 single；退化检索 live P95 约 45s，8s 目标未达，准确率上线门槛尚未证实；验证结果与后续工作见 [reports/multi_agent_eval.md](../../reports/multi_agent_eval.md)。
