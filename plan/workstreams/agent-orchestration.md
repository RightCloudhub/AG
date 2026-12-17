# 工作流：Agent 编排（核心）

**覆盖需求**：FR-AG-01 ~ 08、FR-AN-01/02 · **相关阶段任务**：P1-AG-*、P2-AG-*、P3-PERF-01/05
**负责人**：Agent 编排与 Prompt 工程（1-2 人）

## 1. 循环状态机

⚠ 差异（2026-10-23）：增加可配置的需求登记表模式，复用现有循环与检索栈，
用四态需求、代码不变量、增量进度和独立充分性提示控制检索与停止。
默认关闭；无 LLM 时保持原流程。有效轮数仍受既有护栏限制，依赖阻塞会
显式保留未完成项。实现、配置与验证口径见
[REQUIREMENT_REGISTER.md](../../docs/design/REQUIREMENT_REGISTER.md)。

```
问题 → [筛查/闲聊/分诊] ─简单─→ 向量 + BM25 → RRF → 重排 → 单次生成 → 答案
          │复杂
          ▼
      Planner(分解) → Executor(选工具+检索) → Critic(证据充分?)
          ▲                                       │
          └────── 不充分：下一跳/改写子问题 ←──────┤ (未触顶)
                                                  │充分 或 触顶
                                                  ▼
                                    答案生成(+推理链) / 诚实兜底
```

每一步读写 Memory；护栏在循环入口检查（跳数/调用次数/token 预算）。

**运行时（ADR-005，已采纳）**：循环基于 LangGraph `StateGraph` 实现 —— 分诊/Planner/Executor/Critic/生成为节点，Critic 动作枚举（§2.4）映射为条件边路由，`recursion_limit` 作为自研护栏之外的最终兜底。仅使用 LangGraph 的图/状态/checkpoint/事件流能力，**不引入 LangChain 的检索与链抽象**——检索走本项目工具接口，LLM 调用走自研网关（ADR-003）。评估过程与否决 AgentScope/组合方案的理由见 [tech-stack.md ADR-005](../engineering/tech-stack.md)。

## 2. 组件职责与接口

### 2.1 分诊器（FR-AG-01，阶段三）
- 规则前置，可选轻量分类器受剩余预算约束；复杂、含糊或不确定的问题进入深度流程。
- 快速模式固定混合召回和重排，单次生成保留引用/蕴含校验；失败或软预算耗尽升级深度，保留证据和已花费成本。
- `mode` 与旧 `force_agentic` 的优先级由共享 policy 解析；每次请求使用独立配置。实时深度默认 classic agentic，登记表 opt-in；离线为 deterministic agentic。
- 验证口径：分诊开启后整体 Accuracy 损失 <2pp（P3-EV-02）。

路由标签的双人标注与生产阈值验收仍 Pending；提交的 dev/heldout 是 `draft_auto` 工具样例，
不得用作独立人工标签证据。细节见 [分层实施与验收](triage-bench-ops.md)。

### 2.2 Planner（FR-AG-02）
- 输入：原问题 + Memory 摘要；输出：子问题 DAG（节点=子问题，边=依赖）。
- POC 先支持链式；MVP 支持树状/图状，且允许"占位子问题"——依赖前序结果才能具体化（如"X 的母公司是谁"→ 得到 Y 后生成"Y 的 CEO 是谁"）。
- 结构化输出（JSON Schema 校验），解析失败自动重试（上限 2 次）。

### 2.3 Executor（FR-AG-03）
- 对就绪子问题（依赖已满足）：选择工具（向量/图/全文，可多选）→ 并行执行 → 证据写入 Memory。
- 工具选择策略：关系型子问题优先图检索；语义型优先向量；专名精确匹配加全文。由 LLM 按工具描述选择，附选择理由（入推理链）。
- 外部工具（FR-AG-08，P2 需求）：注册制接口预留（名称/描述/参数 Schema/权限声明），阶段五落地。

### 2.4 Critic（FR-AG-04）
- 两级判定：子问题级（当前证据可回答该子问题？）与全局级（全部证据可回答原问题？）。
- 输出动作枚举：`sufficient` / `next_hop`（给出新子问题）/ `rewrite`（改写当前子问题）/ `give_up`（判定图谱无此知识）。
- 借鉴 ReAct/Reflexion/Self-RAG：判定须引用具体证据编号，禁止裸判断。

### 2.5 Memory（FR-AG-05）
- 内容：子问题 DAG 状态、证据集合（去重）、已探索图路径集合、已排除假设、各步耗时/成本。
- 防死循环：新子问题与已探索项做规范化相似比对，重复则拒绝并强制 Critic 换方向；同一图路径不二次检索。
- 作用域：单次查询内存态 + 结束后随推理链落库（FR-AN-04）。
- 实现（ADR-005）：状态承载于 LangGraph typed state，持久化经 checkpointer（同时服务审计回放）；去重比对、排除假设等判断逻辑自研——框架只存状态，不做语义判断。

### 2.6 护栏（FR-AG-06/07）
| 护栏 | 默认值 | 触顶行为 |
|---|---|---|
| 最大跳数 | 4（`guardrails.max_hops`） | 停止循环，基于已有证据生成"部分答案 + 未解决子问题清单"或诚实兜底 |
| 最大 LLM 调用 | 16（`guardrails.max_llm_calls`） | 同上 |
| 单查询 token 预算 | 可配置 | 同上，并记录熔断事件（FR-OP-02 联动） |
| 单查询超时 | 默认 60s；API `timeout_ms` 只缩短 | JSON/SSE/CLI 共用准入前开始的毫秒 deadline；fast 软预算默认 6s，升级使用剩余时间；取消后不再启动依赖调用 |
| LangGraph recursion_limit | `2 × 跳数上限 + 10`（`guardrails.min_recursion_limit()`；配置值 18） | 最终兜底：正常情况下不应触达（自研护栏先行拦截），触达即视为护栏缺陷，兜底输出并记录告警 |

**诚实兜底（AC-7 关键）**：证据不足时输出固定结构："无法基于现有知识回答 + 已探索路径摘要 + 缺失的关键信息"。生成层校验：答案中每个事实性论断必须绑定证据引用，无引用论断拦截重生成（上限 1 次，仍失败则降级为兜底输出）。

上面的重生成限深度流程；快速流程只尝试一次生成，校验失败立即升级。最终释放前复核
文档/分块 revision 与租户 generation；失效证据在原预算内刷新或返回部分/无答案，禁止
发布旧证据对应的新缓存。SSE 首进度先于慢设置，迭代器由 worker/async bridge 推进。

## 3. 推理链契约（FR-AN-02，P2-AG-06 定稿）

```json
{
  "query_id": "…", "question": "…", "route": "agentic|fast_path",
  "steps": [{
    "hop": 1, "sub_question": "…", "depends_on": [],
    "tool_calls": [{"tool": "graph_path", "reason": "…", "hits": ["node/edge/chunk 引用"]}],
    "evidence_ids": ["…"], "conclusion": "…", "critic_action": "next_hop"
  }],
  "answer": "…", "claims": [{"text": "…", "evidence_ids": ["…"]}],
  "status": "answered|partial|no_answer", "cost": {"llm_calls": 0, "tokens": 0, "latency_ms": 0}
}
```

此 JSON 同时服务：可视化（FR-AN-03）、审计落库（FR-AN-04）、评测归因（EV 工作流）。

## 4. 模型分级（P3-PERF-05）

| 角色 | 模型档位 | 理由 |
|---|---|---|
| Planner / Critic | 强模型 | 分解与判定质量决定上限 |
| Executor 工具选择、分诊 | 轻量模型 | 高频调用，任务模式化 |
| 答案生成 | 强模型 | 面向用户的最终输出 |

⚠ 差异（2026-11-04 补记）：代码中 Critic 与 Fast Path 答案已用轻量模型（P95 优化），未做配对评估；
是否保留由 [V3-09](../../docs/design/ARCH_OPTIMIZATION_V3.md) 的 live 配对决定。

Prompt 与模型配置全部外置于配置文件，变更须过评测集回归（P5-GOV-03 机制自阶段三起执行）。

## 5. 多 Agent 集成（2026-11-04）

⚠ 差异：`MULTI_AGENT.md` 的集中 register-update LLM 尚未采用；当前 researcher
直接提交 Requirement 提案，由 Merge 单写者校验并发布。失败分支目前仍向调用方抛出，
指定 saver 的原生恢复已验证，HTTP 自动恢复与失败费用持久化未交付。supervisor 会派发
所有可负担的 ready 需求，信号量控制实际并发；no_progress 尚无独立退出判据。

本轮将架构 V3 与多 Agent 合入独立集成分支，恢复默认 live DAG，保留显式 register / multi。
局部预算通过 parent 同步计入根预算，角色客户端保留共享熔断，v4 初始化包含全部通道。
操作阶段指标继续使用 `LLMRole`；模型分工和 req_id / branch_id 归因使用 ledger 的 `role`。
配置真实字段为 `agent.max_research_calls`、顶层 `roles`，未提供 `AGR_AGENT_MODE` 别名。

用户确认本轮范围为可靠集成，独立缺陷继续挂账。验证、关闭项和后续验收见
[集成记录](../../docs/reviews/ARCH_V3_MULTI_INTEGRATION.md) 与
[IMPORTANT.md](../../docs/reviews/IMPORTANT.md) §6；不据此翻转 multi 默认值。
