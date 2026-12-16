# 三分支审查与 merge 修改建议

原始审查日期：2026-11-04。原目标集成分支：`merge/integration@1fc56898`。

验收清单更新：2026-11-10，核对当前 `feat/graphrag-integration@117b077` 及工作区。
§1–§6.3、§6.5 保留原始审查结论、当时的验证结果与证据位置；集成后的验收状态见 §6.4。
三分支已完成工程集成，multi 仍需显式开启；剩余缺陷和线上启用条件尚未全部关闭。

本文按「范围确认 → 独立审查 → 交叉核对 → 离线验证 → 合并建议」逐步形成。
结论只针对下列提交；区分代码事实、本次实测、分支自述和待验证风险。

**原审查总体建议：先更新设计契约，优先合入修复后的 A；B 先恢复默认 live 兼容性、统一预算与熔断、修复失败边界，再以显式实验模式合入。当时三个 HEAD 不适合直接整体合并后上线。**

| 对象 | 审查判断 | 合并条件 |
|---|---|---|
| A：架构 V3 第一批 | 基础修复价值高，工程门禁通过；HTTP 成功响应计量有遗漏 | 修复 A-01 后可优先推进；严格并发预算需补 A-02；live 行为单独配对验收 |
| B：多 Agent 实现 | 真实并发与恢复实现有价值；默认路由、失败计量和截止时间存在关键问题 | 完成 B-01…B-06 及 §6.2 的整合；保持显式选择，不能靠当前 `single` 名称证明兼容 |
| D：设计文档 | 约束和分步思路值得保留；基线与验收判据需修订 | 更新到当前集成基线，明确采纳的实现偏离，修正非劣与恢复定义 |

## 1. 审查范围与基线

| 标识 | 分支 / HEAD | worktree | 相对自身分叉点的变更 |
|---|---|---|---|
| A | `feat/arch-v3-batch-1@d880247f` | `/home/arch1/.herdr/worktrees/AG/feat-arch-v3-batch-1` | 71 文件；43 个源码文件、14 个测试文件；1 提交 |
| B | `feat/multi_agent@c9adb45f` | `/home/arch1/.herdr/worktrees/AG/feat-multi_agent` | 72 文件；41 个源码文件、11 个测试文件；10 提交 |
| D | `docs/multi-agent-design@39958a61` | `/home/arch1/.herdr/worktrees/AG/feat-multi-agent` | 5 个文档文件；1 提交 |

- A、B 的共同基线均为 `1fc56898`，即当前集成分支。
- D 的基线为 `844d2b0f`，与当前集成分支比较为落后 21 提交、独有 1 提交。审查其新增设计时使用 `git diff <merge-base> <branch>`，不把基线落后误报为本次删除。
- 三个 worktree 在开始审查时均干净；当前工作区开始时也干净。
- 本次交付为审查文档；运行验证时使用隔离的临时输出，不修改三个分支的实现。

### 1.1 已确认的交叉修改

A 与 B 共同修改 12 个文件：`CLAUDE.md`、`configs/default.yaml`、`docs/ARCHITECTURE.md`、`docs/reviews/IMPORTANT.md`、`agent/loop.py`、`agent/loop_stream_events.py`、`agent/state.py`、`app/query_agent.py`、`app/query_stream.py`、`core/enums.py`、`llm/factory.py`、`llm/provider.py`（源码路径前缀为 `src/agentic_graphrag/`）。

其中 LLM 预算/角色绑定、状态版本/迁移、图路由与 SSE 需要语义级整合，不能只以文本冲突消失为验收依据。

本文 P1 表示相应合入/启用阶段必须解决的问题；P2 表示需要本轮收口或明确挂账的问题。探针使用离线替身，不代表已向真实服务付费；其用途是验证代码是否按收到的响应和 usage 正确控制、记账。

## 2. A：架构 V3 第一批实现与文档

### 2.1 实现优点

1. **修复的是实际控制流错误。** `advance_past_skipped()` 在 executor 内越过未解析依赖、排除项和重复项；跳过不耗 hop、不进入 Critic、不覆盖前一步结论，并写出结构化原因。全部跳过后的预算/超时检查也有回归测试。
2. **递归上限有结构推导。** 将答案补证回边和同 hop 兄弟节点纳入 `2 × hops + 10` 上界，优于仅提高常数；同时补全新查询初始通道，避免复用 thread 时继承旧控制状态。
3. **聊天调用次数具备并发预留。** `BudgetTracker.reserve_call()` 在远程调用前加锁占位，成功后结算；可解析的 HTTP 成功响应即使 choices 无效也保留计量。工具规划与查询 embedding 接到查询预算，消除了部分旁路。
4. **熔断具有进程生命周期。** 按 endpoint/model 共享状态；半开探测独占、取消释放许可、迟到响应不能关闭新一代熔断，且 400/413/422 不污染后端健康判断。
5. **遥测更可用。** 新增逐角色调用/耗时/失败、embedding 次数、单调查询计数、分路由延迟直方图；日志和审计实际接入脱敏，span 改为记录问题长度。
6. **回归覆盖扎实。** 本次独立运行得到 1105 passed、4 xfailed、91.68% coverage；Ruff、格式、mypy 和代码规模检查均通过。四个 xfail 是已有项目债务，不能当作新增通过项。

关键依据：A 的 `agent/loop_handlers.py`、`agent/guardrails.py`、`agent/state.py`、`governance/budget.py`、`llm/circuit.py`、`app/query_run.py` 及新增的对应测试。

### 2.2 实现不足与修改要求

**A-01 · P1 · HTTP 200 的外层解析错误仍漏记调用（本次复现）。**

- 位置：`llm/transport.py:33`、`llm/provider.py:145`、`llm/accounting.py:13`。
- 触发：上游返回 HTTP 200，但 body 不是合法 JSON，或 JSON 顶层为数组而非对象。
- 原因：`post_json()` 在返回前执行 JSON/对象校验；异常被 `_metered_chat()` 当作尚未完成的远程请求，调用 `release_call()`。已有测试只覆盖 `_post()` 返回 dict 后的 choices/usage 校验。
- 本次结果：`max_llm_calls=1` 时连续两次 HTTP 200 均被发送，`llm_calls=0`、`parse_failures=0`。对照组 `{"choices": []}` 正确记为 1 次，并阻止第二次调用。
- 建议：区分「没有收到成功响应」与「成功响应无法解码」；把响应状态、可用 usage 和解析状态传到统一结算层。无 usage 时明确标记未知，不能释放已完成响应的调用额度。
- 验收：200 非 JSON、200 非对象、错误 usage、错误 choices、取消、网络失败分别覆盖；已完成响应始终有一次记账，解析失败单独计数。

**A-02 · P1（启用并发前）· token 上限仍是事后停止阈值（本次复现）。**

- 位置：`governance/budget.py:100`、`llm/provider.py:145`、`llm/provider.py:191`。
- `reserve_call()` 只预留聊天调用次数；chat/embedding 都没有预留在途 token，普通 chat payload 也未绑定剩余输出额度。
- 本次结果：全局 token 上限 100，两个同时获准的调用各返回 80 token，最终正确结算为 160 token。这里应保留实际用量，问题在于发送前没有约束。
- 这是既有 token 控制方式未闭合的边界，不能声称 A 已提供严格并发花费上限。B 的分支额度也不能替代根预算，尤其在异常与恢复时。
- 建议：由同一个根预算原子预留「输入上界 + 最大输出」，child scope 使用根预算许可，完成后按实际用量结算；embedding 纳入同一机制。

### 2.3 V3 文档评价

优点：`docs/design/ARCH_OPTIMIZATION_V3.md` 清楚区分第一批已交付与 V3-01…15 待做；目标给出量化验收；坦诚披露 live 未测、小样本和不可复算的历史 P95；`CHANGELOG.md:31` 列出离线配对及三个预期差异。

不足：G4「计量可信、并发不超限」比第一批实际能力更强，需补充 A-01/A-02 的限制；V3-09 的角色注册表、V3-12 的 v4 状态与 B 已实现的同名方向缺少统一契约。A 改变 live 的 20→16 调用上限、工具规划计费和共享熔断，但尚无同图同题的 live 配对结果，因此工程合入与线上启用须分别验收。

## 3. B：多 Agent 实现与文档

### 3.1 实现优点

1. **是真实研究者并发。** LangGraph `Send` 扇出完整 retrieve/reason 子图，信号量限制同时工作的研究者；测试验证并发 3 的模型阶段重叠、并发 1 的串行执行及依赖排序。
2. **状态边界明确。** 类型化 `Proposal`、`BranchEvent`、`BudgetEntry` 配合稳定 entry ID、追加 reducer；研究者不直接写共享 register，Merge 执行不变量校验后发布。
3. **缓存与租户边界有防御。** 去重键包含 tenant/run/规范化工具参数；single-flight 避免重复检索；成功空结果可缓存，失败可重试；缓存证据在进入研究者模型之前再次检查归属。
4. **利用了框架真实恢复能力。** 测试验证同一个 saver 上恢复失败分支时，成功兄弟不重跑；恢复 thread 以租户和外部 thread ID 哈希，并核对原问题。应保留这项能力，但不能把它等同于 API 自动恢复。
5. **预算与模型配置有增量价值。** 提供角色模型、价格可选配置、分支额度、verifier/Writer 预留、批量验证归因；未知美元成本标为 null，避免虚构成本收益。
6. **报告诚实披露负面结果。** `reports/multi_agent_eval.md` 保留超时在分母中、标出降级向量检索和不完整 token，明确重复题不是独立样本、p 不显著不等于非劣，建议继续保持 multi 关闭。
7. **工程门禁通过。** 本次独立运行得到 1047 passed、4 xfailed、91.63% coverage；Ruff、格式、mypy 和代码规模检查均通过。

### 3.2 已确认的关键不足

**B-01 · P1 · 默认 live 行为已经切换，single 不是原实现的回退开关。**

- 位置：`agent/loop.py:100`、`agent/register_runtime.py:59`、`configs/default.yaml:34`；测试 `test_multi_migration.py:14` 明确断言忽略旧开关。
- 即使 `agent.mode=single` 且 `requirement_register.enabled=false`，只要传入 live LLM，就强制启用 register。角色客户端还改变初始化/Fast Path 的默认模型分工与输出限制。
- 分支报告中的 single 基线是**迁移后的 single-register**；它不能证明从当前集成分支默认旧 DAG 切换后的效果无回退。
- 建议：移除强制启用或引入显式 `legacy/register/multi` 路由策略；在真实迁移基线验收前，默认配置必须复现集成分支。回退开关需要用测试证明能回到原 live DAG。

**B-02 · P1 · 单研究者模型异常会中断整次查询。**

- 位置：`agent/researcher.py:68`、`agent/multi_graph.py:113`、`agent/pipeline_multi.py:62`。
- 研究者只捕获 `BudgetExceeded`；超时、5xx、坏 JSON 等向外传播。`test_multi_runtime.py:233` 的测试主动要求第一次 invoke 抛异常，再由测试显式重用 saver 恢复。
- HTTP `QueryRequest` 没有 thread/resume/checkpointer 字段，普通 QueryApp 请求也不保留可供下一请求复用的 saver。因此「健康分支已完成」不保证用户得到部分答案。
- 建议：保留租户/证据身份违规的 fail-closed；将可恢复模型/工具异常变成带错误原因和用量的分支输出，由 supervisor 决定受限重试或交 Writer。若选择整体失败策略，应明确作为设计变更并提供可用的恢复入口。

**B-03 · P1 · 已支付的失败调用在恢复后丢账，可突破分支调用上限（本次复现）。**

- 位置：`agent/researcher.py:60`、`agent/researcher.py:69`、`agent/researcher.py:96`、`agent/research_budget.py:10`。
- 原因：局部 BudgetTracker 在调用后已有 usage，但结构化输出解析失败使节点无法返回 receipt；checkpoint 只保留上一次成功节点的额度。恢复又从旧 receipt 构造新预算。
- 本次结果：设 `max_research_calls=1`，第一次研究者返回坏 JSON，显式恢复后该研究者实际调用 2 次；整次实际调用 5 次，最终 ledger 仅 4 次、60 token（实际 75 token）。
- 建议：支付/结算凭据独立于模型解析和节点成功发布，携带稳定 call ID 并在恢复时去重；不能仅依赖成功节点返回 receipt。此项应与 A 的根预算一起整合。

**B-04 · P1（线上启用前）· Deadline 没有贯穿执行。**

- 位置：`agent/pipeline_multi.py:85`、`agent/multi_bootstrap.py:33`、`agent/multi_supervisor.py:17`、`agent/research_state.py:14`、`agent/multi_writer.py:31`。
- 截止时间只在 supervisor 决策点检查，没有传给 ResearchTask、信号量等待、工具调用和模型客户端；进入 Deep 时又重新起算，未包含此前 triage/Fast Path 用时。
- 本次将初始 deadline 设为过去，仍发生 1 次模型调用，之后才以 timeout 停止。分支 live 报告也承认前台超时后 worker 可能继续消费 token。
- QueryApp 的超时不取消已运行线程是已有问题，A 的 V3-03 也明确待做；multi 放大了这项风险。合并时应共用一个入口 Deadline 和取消/禁止新调用机制，并持久化超时运行的实际用量。

**B-05 · P2 · 非函数关系被误判为冲突（本次复现）。**

- 位置：`agent/multi_conflicts.py:17`、`agent/multi_conflicts.py:39`；对照 `configs/schema/domain_v0.yaml:150`。
- 当前规则只要 entity/relation/scope 相同而 value 不同就生成冲突；没有读取 schema 的 `functional_on`，grounded 也仅检查实体和值是否出现。
- 本次输入合法的 `Acme PARTNER_OF Beta` 与 `Acme PARTNER_OF Gamma`，schema 明确 `functional_on: []`，仍生成一个冲突并把两个 resolved 需求重开为 pending。
- 建议：仅对 schema 声明的函数关系/互斥断言做冲突检查，正确选择 head/tail 方向并处理时间区间；验证关系本身的出处。增加多合作伙伴、多收购对象和不同时期任职的反例测试。

**B-06 · P2 · 验证器批次和最终答案预算容易使正确证据失效。**

- 位置：`agent/multi_verifier.py:26`、`agent/multi_verifier.py:112`、`agent/multi_merge.py:64`、`agent/multi_writer.py:70`。
- verifier 将本轮所有已解决提案放进一次调用，没有设计中的批次上限/按 token 分批；超出固定 4000-token 保守字节界即整批拒绝。不可用/超限被计入语义拒绝次数，最终可能触发退休。
- 本次四个有证据提案就可触发「模型调用 0 次、四条 verdict 全 false/ValueError」。Writer 又固定最多取 8000 token，即使根预算有余量也不扩充上下文。
- 分支报告记录 Writer budget/context 弃答：multi-1 为 11 次（7 次 register 已 clear），multi-3 为 8 次（4 次 clear）。
- 建议：按实际/保守 token 预算组批并共享去重证据；区分 `accepted/rejected/unavailable`，仅真实语义拒绝累计否决；Writer 根据实际提示上下文预留可用预算并限制证据输入，避免表已清空却无法作答。

**B-07 · P2 · 前端未区分预算停止和成功完成（本次复现）。**

- 位置：`web/static/js/chat/progress.js:66`，对应后端 `agent/researcher.py:130`、`agent/multi_events.py:12`。
- `token_budget`、`tool_budget`、`call_budget` 三类真实研究者 outcome 均映射为 `done`；只有 `error/rejected` 映射为 `failed`。现有 UI 测试只检查手动 stop/fail 和 rejected，没有覆盖这三种后端事件。
- 建议：为资源耗尽显示 stopped 与具体原因，并在最终链和审计中保留 branch_id/req_id，减少用 hop + 问题文本回配分支的歧义。本次检查了纯函数事件映射，未重新执行浏览器视觉验收。

### 3.3 实现文档与评测的不足

- `docs/ARCHITECTURE.md` 说明了当前真实结构，然而没有按仓库约定在 workstream 中列出相对 D 的「⚠ 差异」；集中 register update、失败分支隔离、no_progress 和翻转默认的条件已经变化。
- 报告的 single→multi 三臂并不对称：single 仅 seed 11；候选三次重复；不同 seed 对应两个代码版本；31 道 POC 足以暴露风险，不足以证明目标收益。
- 只有 1/93 个 multi-3 查询记录到兄弟需求；几乎没有验证设计最主要的收益面。需要专门的多实体/比较题，并固定或分层分析分解计划。
- live seed 11：single 27/31，multi-1 和 multi-3 均 24/31；P95 约 45s，受超时截尾。当前证据支持继续实验，不支持默认迁移或生产效果通过。
- 这些 live 数字均来自分支入库报告，本次没有重跑 live。`register_init` 等 Prompt 已变更，而报告用无 LLM 的 G2 覆盖 dev 题目来说明开发集回归；这不能验证新 Prompt。需补使用真实角色路径的 dev 回归和合法/畸形输出替身回归。

## 4. D：多 Agent 设计文档

### 4.1 优点

1. 将目标限定在同一依赖深度的独立需求，明确纯链式问题不因并发提速，也不承诺并行直接提高准确率。
2. 保留有界执行、ToolRegistry、单写者、Candidate 引用闭包、租户隔离和默认离线；避免引入自由对话式代理或新运行框架。
3. 提前讨论共享缓存、预算、reducer、trace 的并发风险；对 LangGraph 检查点原先不确定的能力保持审慎表述。
4. 迁移拆为状态层、并发 1、并发 3、角色配置、评测后切换；要求逐步可回退，验收包含单测、静态检查、离线地板。
5. 配对三臂、禁用缓存测时、重复题样本口径、链式与比较题分层等评测要求有价值，应保留并强化。

### 4.2 不足与建议

**D-01 · P1 · 非劣判据不成立。** §5 用「McNemar 不显著劣于 C 且点估在噪声内」作为无回退条件；未显著只是证据不足。应预先确定可接受准确率下降界限、样本量/功效和置信区间判据；对重复题按 question ID 聚类，延迟同时报告失败率与超时截尾。B 的报告已经正确指出这个问题，应回写设计。

**D-02 · P1 · 设计与实现的决策尚未对齐。** §0.2-3/§2.5 要求研究者只交证据、每轮一次集中 register update；B 使用逐研究者 Requirement 提案，没有那次集中 LLM update。§0.2-6 要求失败分支返回错误增量；B 选择原生整体失败后显式 checkpoint 恢复。两种设计各有取舍，必须明确采纳哪个，并重新定义并发 1 的等价性基线。

**D-03 · P2 · 冲突与停止规则缺少可执行约束。** 未定义哪些关系是互斥、时间区间如何比较；冲突需求依赖双方时，若双方未 resolved，可能根本不可调度。应定义冲突的阻塞方向、证据来源、解冲突后原需求的状态迁移；no_progress 也需要明确状态指纹、计数与退出结果。

**D-04 · P2 · 预算台账口径有歧义。** §0.2-5/§2.9 一处要求唯一 provider 计量、Merge 归因，另一处又写 `record_call(... role, req_id)` 与 snapshot ledger。应画清预留、远程完成、解析失败、归因、恢复的唯一数据流；加锁本身不等于在发送前控制额度。补上 Writer/verifier token 预留、deadline 与取消的契约。

**D-05 · P2 · 基线与命令已过时。** D 从 `844d2b0f` 分叉；其计划升级到 v3，而当前基线已是 typed v3，B 已到 v4。B 实际使用 `agent.max_research_calls` 与顶层 `roles`，没有实现 `AGR_AGENT_MODE` 的 Settings alias。因此设计中的环境变量示例不会开启 B 的 multi；`--run-name` 虽真实存在，也只命名输出，不设置模式/并发。应改为实际可运行的配置或 `scripts/eval_multi_agent.py` 命令，并明确并发数及缓存策略。

**D-06 · P2 · 检查点能力应按实测更新，而恢复边界须保留。** B 的测试证明指定 saver 的原生失败分支恢复可行，不应继续笼统断言无法做到。与此同时，这不证明默认 HTTP 请求可恢复、跨进程可恢复、已支付用量完整，或 v3 运行能直接续进 v4 多 Agent 图。应将这些能力逐项列出已验证/未交付状态。

## 5. 验证记录

本次用 Git 导出固定提交到 `/tmp/ag-merge-review-20261104-o5sybsnr/{arch,multi,base}`，复用项目 `.venv`。未启用真实 LLM、Neo4j 或 Qdrant。

| 检查 | A | B |
|---|---|---|
| `ruff check --no-cache src tests scripts` | 通过 | 通过 |
| `ruff format --check --no-cache src tests scripts` | 507 文件通过 | 532 文件通过 |
| `mypy` | 356 源文件通过 | 377 源文件通过 |
| `python scripts/check_code_metrics.py` | 通过 | 通过 |
| TypeScript 5.9.3：`tsc --project web/jsconfig.json` | 通过 | 通过 |
| 全量 `pytest tests/unit --cov=agentic_graphrag --cov-fail-under=80 -q` | 1105 passed / 4 xfailed；91.68% | 1047 passed / 4 xfailed；91.63% |
| 本次针对性探针 | HTTP 200 解析丢账；并发 token 超限 | 失败恢复丢账；deadline 后调用；非函数关系假冲突；验证批次超限；UI 停止状态 |

环境说明：最初沙箱内两个分支均停在 TestClient，原始基线同一测试也停滞；沙箱外同一解释器的完整套件通过。不是本次分支回归。覆盖率与各分支历史自报略有差异，表内为本次实测值。

### 5.1 本次离线配对

通过现有 QueryApp 路径运行，关闭 LLM 和答案/检索缓存；B 显式设 `agent.mode=multi, max_parallel=3`，验证 `--no-llm` 确实回到确定性路径。

| 数据集 | 集成基线 | A | B | CI 下限 |
|---|---:|---:|---:|---:|
| POC agentic | 31/31 | 31/31 | 31/31 | 30/31 |
| POC triage | 31/31 | 31/31 | 31/31 | 30/31 |
| G2 | 200/200 | 200/200 | 200/200 | 196/200 |
| compositional probe | 54/54 | 54/54 | 54/54 | 52/54 |
| negative probe | 20/20 | 20/20 | 20/20 | 19/20 |

10 组候选地板检查及 `scripts/eval_compare.py --fail-on-worse` 均退出 0；精确 McNemar 均 p=1，正误翻转为 0；所有报告行的 LLM 调用为 0。相同 G2/pilot 金标执行 `audit_gold.py --max-flagged 0`，200 题、0 flagged。

进一步比较预测文本、状态、路由、步骤、hop、探索路径、逐步骤问题/结论/证据/工具与 Critic 动作：

- B：336 行全部与当前集成基线相同。
- A：333 行相同；`neg-noparent3-Redwood_Energy`、`neg-noparent3-Apex_Holdings`、`neg-noparent3-Cascade_Bio` 三行仍为正确的 `no_answer`，steps 从 2→1、hop 从 3→1；移除未解析依赖后的无关检索，使答案中的探索摘要相应缩短，与 A 的变更记录一致。
- 新增成本字段和状态版本属于预期契约变化，不按控制流差异处理。上述比较不要求随机 query/thread ID 或耗时逐字节相同。
- 这是离线正确性和兼容性证据；单轮本机毫秒级耗时不用于声称 live 提速，也不能验证 multi 研究者的模型效果。

### 5.2 复算入口与证据

临时输出位于 `/tmp/ag-merge-review-20261104-o5sybsnr/`：

- `arch-pytest-final.log`、`multi-pytest-final.log`：本次全量单测和覆盖率。
- `arch-mypy.log`、`multi-mypy.log`：类型检查。
- `arch-probes.json`、`multi-probes.json`、`web-probes.json`：本次边界探针结果。
- `evals/{base,arch,multi}/<dataset>/`：逐题 JSONL、accuracy；候选目录含 `paired.json` 和 `checks.log`。
- `comparison-results.json`：逐题差异及配对统计；`gold-audit.json`：金标审计。
- `merge-results.json`、`*-merge-tree.txt`：隔离 Git 对象目录中的合并预演结果。

`run_offline_review.py` 调用原 `run_cases_main()`，仅设置临时 `cfg.eval.report_dir` 并显式传 `--no-llm --memory-graph`；没有改评分器或运行逻辑。这样避免既有 CLI 把 `--out` 同时当目录和文件的问题。该 CLI 问题基线已存在，B 的报告也已披露，不归因于这三个分支。

这些临时路径是本机复核附件，可能被系统清理；本文已保留主要数值与触发条件。后续修复应将相应探针转成分支内的回归测试。

## 6. 合并顺序与修改清单

### 6.1 文本冲突：已执行 merge-tree 预演

| 组合 | 冲突文件 |
|---|---|
| 当前 integration + D | `docs/reviews/IMPORTANT.md` |
| A + D | `docs/reviews/IMPORTANT.md` |
| A + B | `CLAUDE.md`、`docs/ARCHITECTURE.md`、`src/agentic_graphrag/llm/provider.py` |
| B + D | `docs/ARCHITECTURE.md`、`docs/reviews/IMPORTANT.md` |

共同修改 12 文件不等于 12 个文本冲突。以上由 `git merge-tree --write-tree --name-only` 对固定 HEAD 得到；Git 对象写入临时目录，没有对真实分支执行 merge、cherry-pick 或 commit。三方最终冲突仍需在选定修复后的提交上重新检查。

### 6.2 必须处理的语义冲突

| 编号 / 领域 | 当前碰撞 | 具体修改建议 | 合并后验收 |
|---|---|---|---|
| I-01 · P1 · 预算唯一来源 | A 的共享根 `BudgetTracker` 负责预留、结算、角色指标；B 在各子任务新建 tracker，再由 `pipeline_multi.py:65` 直接覆盖根计数 | 保留 A 的计量/结算能力；让 B 的 scope 成为根预算授权的子额度。ledger 只存可幂等归因凭据，禁止在终点用求和赋值替代根计量 | 并发 1/3、失败、取消、恢复下，实际 calls/tokens 与根预算、链、ledger 一致；embedding 不丢，失败也留账 |
| I-02 · P1 · 角色客户端与熔断 | A 的工厂建立进程共享 breakers；B 新增 `llm/roles.py:25` 每次选角色都创建全新 `CircuitBreakerSet`，该文件不会产生文本冲突 | 角色选择保留共享熔断作用域，按真实 endpoint/model/调用类型取 breaker；预算仍按查询隔离。不能只在 provider 冲突块中保留 `circuits=` 就结束 | 查询 1 的 researcher 上游故障能阻止查询 2 同模型的无效请求；其它健康模型可用；半开始终单探测 |
| I-03 · P1 · provider 执行顺序 | A 改 transport/accounting，B 加 `completion_payload()`、`for_role()`、`for_budget()` 与输出上限 | 组合为：解析角色/模型 → 请求及输出预算预检 → 原子预留 → HTTP → 无论解析结果如何结算 → 校验/返回。保留 A 的 `circuit_for(tier)` 接口和 B 的客户端能力 | 同时跑两分支 provider/role/失败记账测试，另加组合回归；不能用整文件 ours/theirs 丢弃另一侧能力 |
| I-04 · P1 · 角色归因与指标 | A 的 `LLMRole` 区分 planner/composer/entailment/embedding；B 的 `ModelRole` 只有 triage/researcher/verifier/writer，局部 usage 不进入根 `by_role` | 区分「执行角色」与「操作阶段」，建立显式映射；台账保留 req_id/branch_id，监控 role 标签保持低基数 | 非零 multi 工作在 `metadata.llm_by_role` 与 Prometheus 中可见，角色用量不缺失、不重复，模型切换有清楚归因 |
| I-05 · P2 · 状态与恢复 | A 补全初始控制通道；B 升到 v4 并增加 reducer、tasks、deadline、run_id；D 仍计划升到 v3 | 保留 B 的 v4 类型/迁移与 A 的全部 reset 字段；新运行重置 deadline，resume 使用原 deadline；注明旧状态能读取与旧图能续跑的区别 | v1/v2/v3 读取、新运行复用 thread、v4 Send pending writes、租户不匹配均有测试；保存状态无额外共享可变对象 |
| I-06 · P1 · 路由与回退 | A 修复现有 DAG；B 把 DAG 限制到离线，D 又承诺默认不变 | 将 `legacy/register/multi` 选择集中为策略，或恢复原 register 开关；`multi=false` 必须能恢复原线上链路，不能只改模式名称 | 默认 YAML + live stub 实际执行旧 DAG；显式 register/multi 各执行目标图，HTTP/SSE 一致 |
| I-07 · P2 · 文档与前端 | A 的指标/状态说明、B 的新图、D 的待实现说明会共存；UI 仅有 SSE branch ID | `ARCHITECTURE.md` 写实际运行；`MULTI_AGENT.md` 写目标、已接受偏离和剩余项；V3 保留基础加固路线。workstream/IMPORTANT/CLAUDE 同步；补 B-07 事件映射 | 配置和命令可直接运行；默认值只陈述一次；错误/预算停止到 SSE、最终链、HopRail 的含义一致 |

这些整合风险根据两侧最终源码静态确认；由于未选择冲突解决方案，本次没有声称「合并后完整测试已通过」。独立分支绿灯不能替代组合验证。

### 6.3 建议的提交顺序

1. **M0 — 更新 D 的设计契约。** 将 D 的新增文档变更整理到当前集成基线；保留当前 IMPORTANT 中仍有效的状态和历史迁移，补本次差异。明确逐研究者提案还是集中 register update、失败隔离还是显式恢复、角色模型映射和真正的旧路径回退。修正 D-01 的统计判据与 D-05 的示例。
2. **M1 — 修复并合入 A 的基础加固。** 先补 A-01 的 transport 层反例并修复结算；原有 skip/recursion/reset、共享熔断和遥测保留。A-02 进入统一预算实现，严格并发预算未完成前不能作为已达标能力发布。A 的 live 上限变化仍需要配对验收。
3. **M2 — 在 B 上恢复兼容与统一基础设施。** 优先处理 B-01、I-01…I-06，再组合 provider、角色客户端、模型配置与 v4 状态。把 `fa360c3`、`9fe1bcc` 中的强制 live 路由与其它修复拆开处理，避免整提交回滚时连带丢掉有效预算修复。
4. **M3 — 修复多 Agent 的业务和退出边界。** 合并处理 B-02/B-03 的错误输出与凭据持久化；落实 B-04 入口 deadline；修复 B-05 的关系约束和 B-06 的验证/Writer 预算；明确 no_progress 退役。B-07 可作为独立小提交收口。
5. **M4 — 在组合后的提交上验收，先保留实验开关。** 重跑两侧测试的并集、所有静态门禁和五组离线地板，运行下节新增契约测试。合入后仍由显式配置开启 multi；上线回退需要保留原 live DAG。
6. **M5 — 完成真实效果评估后单独决定默认值。** 补旧 live DAG / single-register / multi-1 / multi-3 四臂，使用同一代码版本、图、模型策略和健康检索栈；相同题/顺序重复，关闭缓存测时，配置价格，保留超时和失败实际用量。开发集与有独立兄弟需求的目标集都应覆盖；满足预先定义的非劣、费用和 P95 条件后，再单独提交默认切换。

选择四臂是因为 B 已改变 single 的含义。对比并发 1 与 3 时还要固定/分层登记表的分解计划，避免把模型分解波动解释为调度器提速。

### 6.4 合并验收清单

状态口径：`[x]` 表示该行限定范围已有通过证据；`[~]` 表示部分完成；`[ ]` 表示尚未满足。
部分完成项须满足关闭条件后才能勾选。历史工程验证、当前回归和线上效果分别记录，
已合入代码不等于已通过上线验收。

#### 6.4.1 逐项状态与关闭条件

| 编号 / 验收项 | 状态 | 当前证据与关闭条件 |
|---|---|---|
| AC-01 · 默认路由与离线回退（B-01 / I-06） | `[x]` | single 尊重 register 开关，显式 multi 才选择新图；默认入口保留原客户端和额度，离线保持确定性回退。[集成记录][merge-review]及本次迁移/运行回归通过。此项关闭路由兼容问题；后续默认 Critic `planned` 的行为变化见[耗时优化记录][latency-review]，不声称与 `1fc56898` 全部输出相同。 |
| AC-02 · HTTP 200 失败计量（A-01 / I-03） | `[x]` | A-01 已在当前工作区实现并离线回归通过：`ResponseDecodeError` 区分 HTTP 200 非 JSON/非对象解码失败与网络失败；已完成响应恰好记一次调用，解析失败单列，未知 tokens 不当作已知零，取消/网络失败继续释放预留。仍为离线替身验证，未做 live 配对。 |
| AC-03 · 并发根预算与完整对账（A-02 / I-01 / I-03） | `[~]` | 子预算已向根原子预留调用槽并同步结算，入口 chat/embedding 与阶段用量保留；本次组合回归通过。在途 token 尚无原子预留。关闭须扫描调用上限 1…16、并发 1/3 和 token 临界值，覆盖输入/输出、embedding、Writer/verifier，以及失败、取消和恢复；实际用量、根预算、chain、ledger 一致。 |
| AC-04 · 失败分支交付（B-02 / D-02） | `[~]` | 工具降级保留健康结果；指定 saver 的 Python pipeline 显式恢复可跳过已完成兄弟，相关回归通过。研究者模型异常仍可能中断查询，普通 HTTP 请求尚无对应恢复入口。关闭须覆盖健康分支与 5xx/超时/坏 JSON 分支并存，交付部分答案或产品可用的恢复入口；租户/证据身份违规继续 fail-closed。 |
| AC-05 · 失败凭据持久化（B-03 / D-04） | `[ ]` | 本次运行根预算保留已结算用量；`restore_usage()` 只能恢复 checkpoint 已有计量下限，不能重建未提交的失败 receipt。关闭须验证收到 usage 后解析失败，再以新 runtime 恢复：不漏费用、不突破分支额度、不重跑成功兄弟，稳定 call ID/receipt 可幂等重放。 |
| AC-06 · 统一期限与取消（B-04 / D-04） | `[~]` | 后续已实现入口单调期限、HTTP 各阶段按剩余时间限时、嵌套期限不延长、已完成 chat/embedding 先结算再拒绝迟到结果；本次[期限回归][deadline-tests]通过。仍须补齐 multi 的入口、信号量排队、检索、Writer 前及 resume 组合验收，证明继承同一期限、过期不再发起付费调用，并持久化已完成用量。 |
| AC-07 · 关系冲突与调度（B-05 / D-03） | `[ ]` | 当前检测仍按 entity/relation/scope 下的不同 value 判冲突。关闭须读取 schema 的函数关系方向与时间约束，覆盖 `PARTNER_OF` 等合法多值、真实互斥、时间不重叠事实；冲突需求可调度，解决后的原需求状态正确，无依赖循环。 |
| AC-08 · verifier 与 Writer 预算（B-06） | `[ ]` | verifier 整批超限与 Writer 固定预算限制仍挂账。关闭须按大小/token 分批并去重证据，区分 accepted/rejected/unavailable，仅语义拒绝累计否决；clear register 在足够根预算下可完成带引用答案。 |
| AC-09 · 无进展退出（D-03） | `[ ]` | no_progress 的可执行契约仍待落实。关闭须定义状态指纹、连续计数和退出结果，覆盖相同缓存、无新证据、register 无变化及冲突反复重开；退役原因进入 notes/审计。 |
| AC-10 · 共享熔断与角色归因（I-02 / I-04） | `[x]` | 同模型跨角色/查询复用 breaker，健康模型独立；半开单探测、迟到响应与取消许可回归通过。完整 multi 查询的入口 chat/embedding、分支用量进入根成本与操作阶段指标；ledger 的模型角色与 `LLMRole` 阶段口径见[集成记录][merge-review]，跨恢复完整计费仍由 AC-05 验收。 |
| AC-11 · 状态初始化与已有恢复边界（I-05 / D-06） | `[x]` | 本次回归覆盖 v4 全通道初始化、复用 thread 的新运行重置、v1/v2/v3 读取与 pending writes 迁移、指定 saver 的失败分支恢复及租户/问题身份拒绝。此项限已有状态/图契约；跨进程、旧图直接续入 multi 与 HTTP 自动恢复不在已验证范围，分别由 AC-04/AC-16 收口。 |
| AC-12 · SSE / HopRail / 最终链（B-07 / I-07） | `[~]` | 前端预算停止状态与终态保留已实现：token/tool/call 预算映射为 `stopped`，保留原因与 `reqId`，最终答案到达后不覆盖终态；离线回归通过。仍缺后端最终链/审计的稳定 `branch_id`/`req_id`、历史回放还原及浏览器视觉验收，故保持部分完成。 |
| AC-13 · 最终候选工程门禁 | `[~]` | 历史组合已通过静态检查、覆盖率、五组离线地板及金标审计，记录见 §6.4.2；第一批改动已在当前工作区通过离线门禁（详见 [CHANGELOG](CHANGELOG.md#first-batch-optimization)），但仍在当前工作区未提交。最终待合入的固定提交须重新提供完整门禁结果，工作区新增变更不能沿用历史通过状态。 |
| AC-14 · Live / Prompt 与默认切换 | `[~]` | 后续 single 的合成 dev153/POC31 在线配对已完成；它未覆盖原 DAG/register/multi-1/multi-3 四臂。关闭须补真实角色路径的新 Prompt dev 回归、独立兄弟需求目标集与真实领域留出集，冻结 revision/config/case/模型/图/检索/缓存条件，按预设非劣界限、样本量、费用和 P95 门槛验收；失败与未知用量保留。 |
| AC-15 · 性能推广门禁 | `[~]` | 第一批按保守口径不硬关：G2 200 题 5 轮交替中位数 P95 为 54.05 ms（基线 54.00 ms，已回到基线），均值 39.38 ms（基线 36.75 ms，仍高约 +1.75 ms/题）；`custom` 流模式拆分与纯函数缓存已落地。向主集成/生产推广前仍须在固定候选与约定基线、相同环境/数据/缓存下复测并满足工程性能门槛；线上 P95 改善仍未确证。 |
| AC-16 · 设计与运行契约（D-01…D-06 / I-07） | `[~]` | 设计已修正非劣判据、配置示例，并披露集中 update/逐研究者提案、失败隔离/原生恢复的差异。关闭须明确采纳的取舍、并发 1 等价基线、冲突/no_progress 状态机、唯一预算数据流及跨图/跨进程恢复范围，并同步设计、架构、workstream、CLAUDE 与 IMPORTANT。 |

#### 6.4.2 验证证据与最终候选记录

| 范围 | 已记录的结果 | 适用边界 |
|---|---|---|
| 三分支集成 `e628ea5` | [集成记录][merge-review]：1149 passed、4 xfailed，覆盖率 92.07%；Ruff/format/mypy/TypeScript/代码指标通过；五组离线地板通过，200 题金标零告警 | 证明当时组合的工程验证；P95 退化与未修复项保留。 |
| 图谱扩展集成 `1f7f5ec` | [扩展集成记录][rag-review]：1327 passed、4 xfailed，覆盖率 92.24%；静态门禁、公开契约、五组地板及 G2 dev 通过 | 其性能基线为 `e628ea5`，不能替代相对原 integration 的复核。 |
| 后续 single 优化（已合入 `117b077`） | [耗时优化记录][latency-review]：独立暂存区导出 1429 项单测通过，覆盖率 92.40%；POC/triage 30/31、G2 200/200、组合 54/54、无答案 20/20，金标零告警；完整 dev153/POC31 在线配对完成 | 原报告记录的是当时冻结源码/暂存区的结果。dev 平均耗时减少 13.185%；P95/准确率改善未确证，不能替代 multi 或当前工作区验收。 |
| 本次清单复核（2026-11-10） | 当前 HEAD `117b077` 及已有工作区变更上，下列离线回归 **61 passed**；同时核对当前实现和入库记录 | 本次未重跑全量覆盖率、静态门禁、离线评测或 live，也未做浏览器验收。 |

本次回归命令（无真实模型/服务）：

```bash
.venv/bin/python -m pytest \
  tests/unit/test_arch_multi_integration.py \
  tests/unit/test_multi_migration.py \
  tests/unit/test_multi_runtime.py \
  tests/unit/test_multi_resume.py \
  tests/unit/test_multi_degradation.py \
  tests/unit/test_typed_agent_state.py \
  tests/unit/test_agent_state_migration.py \
  tests/unit/test_llm_circuit_concurrency.py \
  tests/unit/test_llm_deadlines.py -q
```

最终候选提交的验收记录须逐项补齐：

- [ ] 固定候选 SHA、比较基线、配置/数据/模型版本、执行日期与证据路径；明确未提交变更是否包含在验证快照内。
- [ ] `ruff check src tests scripts`、`ruff format --check src tests scripts`、`mypy`、`npx --yes --package=typescript@5.9.3 tsc --project web/jsconfig.json`、`python scripts/check_code_metrics.py` 全部通过。
- [ ] `pytest tests/unit --cov=agentic_graphrag --cov-fail-under=80 -q` 通过，列明 passed/skipped/xfail 与覆盖率；xfail 不计作通过项。
- [ ] POC agentic/triage 各 ≥30/31、G2 ≥196/200、compositional ≥52/54、negative ≥19/20；配对 `eval_compare.py --fail-on-worse` 和金标 `audit_gold.py --max-flagged 0` 通过。
- [ ] 本轮修复涉及的 AC 项附对应回归；剩余项写明责任人/后续 issue、关闭条件和允许启用的范围，避免以单测总数代替缺陷验收。
- [ ] AC-15 性能门禁通过后再向主集成/生产推广；AC-14 通过后单独评审默认切换，期间保持 multi 显式开启。

[merge-review]: docs/reviews/ARCH_V3_MULTI_INTEGRATION.md
[rag-review]: docs/reviews/ARCH_V3_RAG_EXTENSION_INTEGRATION.md
[latency-review]: docs/reviews/ONLINE_LATENCY_OPTIMIZATION.md
[deadline-tests]: tests/unit/test_llm_deadlines.py

### 6.5 重点证据导航

下列链接指向本机 worktree；离开本机时可按 §1 的提交 SHA 和相同仓库内路径定位。

| 主题 | 文件 |
|---|---|
| A 调用预留与角色汇总 | [governance/budget.py](/home/arch1/.herdr/worktrees/AG/feat-arch-v3-batch-1/src/agentic_graphrag/governance/budget.py:100) |
| A HTTP 与结算边界 | [llm/provider.py](/home/arch1/.herdr/worktrees/AG/feat-arch-v3-batch-1/src/agentic_graphrag/llm/provider.py:145)、[llm/transport.py](/home/arch1/.herdr/worktrees/AG/feat-arch-v3-batch-1/src/agentic_graphrag/llm/transport.py:33) |
| A 第一批目标与限制 | [ARCH_OPTIMIZATION_V3.md](/home/arch1/.herdr/worktrees/AG/feat-arch-v3-batch-1/docs/design/ARCH_OPTIMIZATION_V3.md:1) |
| B 默认路由变化 | [agent/loop.py](/home/arch1/.herdr/worktrees/AG/feat-multi_agent/src/agentic_graphrag/agent/loop.py:100) |
| B 失败、receipt 与恢复 | [agent/researcher.py](/home/arch1/.herdr/worktrees/AG/feat-multi_agent/src/agentic_graphrag/agent/researcher.py:57)、[test_multi_runtime.py](/home/arch1/.herdr/worktrees/AG/feat-multi_agent/tests/unit/test_multi_runtime.py:233) |
| B 假冲突与批次上限 | [agent/multi_conflicts.py](/home/arch1/.herdr/worktrees/AG/feat-multi_agent/src/agentic_graphrag/agent/multi_conflicts.py:39)、[agent/multi_verifier.py](/home/arch1/.herdr/worktrees/AG/feat-multi_agent/src/agentic_graphrag/agent/multi_verifier.py:100) |
| B 角色熔断与根预算覆盖 | [llm/roles.py](/home/arch1/.herdr/worktrees/AG/feat-multi_agent/src/agentic_graphrag/llm/roles.py:25)、[agent/pipeline_multi.py](/home/arch1/.herdr/worktrees/AG/feat-multi_agent/src/agentic_graphrag/agent/pipeline_multi.py:65) |
| B 入库评测报告 | [multi_agent_eval.md](/home/arch1/.herdr/worktrees/AG/feat-multi_agent/reports/multi_agent_eval.md:1) |
| D 原设计与评估协议 | [MULTI_AGENT.md](/home/arch1/.herdr/worktrees/AG/feat-multi-agent/docs/design/MULTI_AGENT.md:1) |
