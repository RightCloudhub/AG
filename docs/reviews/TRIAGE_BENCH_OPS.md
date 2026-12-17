# 分层问答、公共评测与知识运维：工程验证

2026-11-04，分支 `feat/rag-triage-bench-ops`。本轮授权的工程实现已完成：Fast/Deep、
共享 deadline 与 SSE、持久化转换、文档运维 5a、双入口检索诊断和六系统评测 runner。
**公共 head-to-head 与 live 验收为 Not Executed，人工路由标注 Pending，5b 并发阶段延期。**
需求登记表保持 opt-in。这里记录未提交工作树的验证，基线为
`1fc56898d215a814f024c568666a22600eb616bf`；具体代码/配置 hash 和门禁结果在
[`validation.json`](assets/triage-bench-ops/validation.json)。

[实施计划](../../plan/workstreams/triage-bench-ops.md) ·
[待验收总账](IMPORTANT.md) · [公共评测操作](../../evals/public/README.md) ·
[迁移与恢复](../ops/RUNBOOK.md)

## 已实现的行为

| 范围 | 最终行为 | 主要验证 |
| --- | --- | --- |
| C-01…03 / L-01…04 | fast 使用 vector + BM25、RRF、重排和一次生成；复杂/含糊问题直接 deep，弱证据/无效声明/部分答案升级；deep 强制深度引擎，闲聊仍零检索 | `test_query_tiers.py`、`test_retrieval_budget.py` |
| C-05 / L-05…07 | JSON/SSE/CLI 从准入前共享毫秒 deadline；默认总上限 60s，override 只缩短；SSE 立即发进度、有界 worker 保持事件循环可响应；取消停止新调用，迟到费用归原请求 | `test_query_deadline.py`、`test_query_setup_deadline.py`、`test_fast_deadline.py`、`test_sse_concurrency.py`、`test_live_sse_stream.py`、`test_provider_usage_capture.py` |
| L-08…09 | 旧模式偏好迁移为 Fast/Deep，plan-confirm 独立；转换建立单独 deep 结果和来源链接，持久键保证重复/重启重放；源记录不可见或失效时重新检索并标明关联未验证 | `test_query_conversion.py`、`test_web_tier_ui.py`、双入口浏览器流程 |
| C-04 / K-01…06 的 5a | 普通/续传原文件保留、异步解析显式 opt-in、修订编辑/启停、reparse、持久命令和派发；按文档串行 fencing 租约，迟到写入/清理不能覆盖新阶段；原子可见性和引用保留 | `test_docops_*.py`、`test_source_artifacts_atomic.py`、`test_query_visibility.py` |
| R-01…03 | 生产与诊断共用检索函数；原始通道、RRF、重排名次/分数保持独立快照；诊断不生成答案；无有效 live embedder 时向量通道 unavailable，零命中且不贡献 RRF | `test_retrieval_tester.py`，含可变 reranker 的快照隔离回归 |
| U-01…04 | Console/Product 共用文档表、chunk 编辑和检索比较；保存/重建状态分离，草稿/冲突/错误可见，刷新保留旧结果；新能力独立由 capabilities 开关 | 浏览器矩阵、真实文档工作流、错误状态注入、类型和模板检查 |
| B-00…12 工具 | 六适配器、独立环境锁、来源/分割冻结、官方 scorer、逐次 quota/费用、恢复/缓存隔离、统计、费用中止/降级与晋升门禁 | `test_public_*.py`、180 个微型 fixture trials；公共执行未进行 |

自动升级保留原 query ID、已花时间/token 和仍可见证据。用户点击转换则创建新 query ID，
保留原回答。查询释放、review 和缓存发布都重新核验文档可见性。没有修改 demo 离线
答案规则来抬高分数，也没有默认开启需求登记表。

Fast 的 6s soft budget 从原始准入时间计起，覆盖 setup、分类、检索、生成与验证；
provider 和 HTTP reranker 的 timeout 同时受当前阶段和原始总 deadline 约束。
阶段超时不会取消原请求；rerank 在批次间耗尽预算时保留已融合证据供 deep 继续。
超时分类 worker 保留自己的到期时间，不能在调用方继续 deep 后重试调用。
新增 11 个回归覆盖慢生成/验证、setup 耗时、重排中止、分类重试、嵌套阶段和取消优先级。

## 工程门禁

| 检查 | 结果 |
| --- | --- |
| `ruff check src tests scripts` | Passed |
| `ruff format --check src tests scripts` | Passed，638 files |
| `mypy` | Passed，458 source files |
| `npx --yes --package=typescript@5.9.3 tsc --project web/jsconfig.json` | Passed |
| `node scripts/check_web_templates.mjs` | Passed |
| `python scripts/check_code_metrics.py` | Passed |
| `pytest tests/unit --cov=agentic_graphrag --cov-fail-under=80 -q` | **1294 passed，4 xfailed；92.62%** |
| 阶段 deadline、分层/检索、setup/取消和费用回归 | 73 passed |
| 最后填写 public manifest pins 后的 operator/acceptance 回归 | 20 passed |

4 个 xfail 是原有规划/改写缺口。两条 warning 分别来自 Starlette/httpx 弃用和原有
Pydantic enum serializer 测试；本次未扩大这两项依赖/测试范围。完整测试已在最终
检索快照隔离、默认 60s 配置和阶段预算修复后运行。

## 离线准确率与配对检查

最终 checkout 重新执行五组离线评测；保留每题 gold、prediction 和计分结果于
[`offline-floors.json`](assets/triage-bench-ops/offline-floors.json)。

| 数据集 / 模式 | 结果 | 仓库门槛 |
| --- | ---: | ---: |
| POC agentic | 31/31 | 30/31 |
| POC + triage | 31/31 | 30/31 |
| G2 | 200/200 | 196/200 |
| Compositional probe | 54/54 | 52/54 |
| Negative probe | 20/20 | 19/20 |

Probe 实际按更严格的 54/54、20/20 调用 floor checker，也通过。
POC 使用 seed triples；G2/probes 使用 pilot triples，全部 `--no-llm --memory-graph`。
输出目录由 `--out` 控制，已修复 accuracy writer 将目录误当文件路径的问题。

基线通过 `git archive` 创建独立快照，使用其原始 Python 源码和配置。
[G2 配对报告](assets/triage-bench-ops/g2-paired-ab.json)：两边 200/200、无翻转，
McNemar **p=1.0**，结论 `no_significant_difference`。本地观测 P95 **61ms → 118ms**，
平均 LLM calls 均为 0。新增生命周期/诊断检查带来可见的本地开销；这不是受控 live
性能比较，不能宣称延迟改善、生产 SLO 通过或统计非劣效。

Gold audit：G2、compositional、negative 都是 0 flagged。额外的旧 POC audit 有
18 flagged，基线完全复现：`gold_unreachable:17`、`path_edge_missing:12`、
`ambiguous_gold:2`（同题可多类）。这是旧 compound/path 标注与现有审计器的兼容限制，
未改 gold 或计分规则来消除提示。两份 POC 审计和三份零问题审计一并保存在本目录资产中。
旧文档的 **93.6%** 仍属于历史合成 live heldout，不能写成这次公共评测成绩。

可复现命令（仓库根目录，已激活 `.venv`；每次使用新的隔离 runtime/output）：

```bash
export PYTHONPATH=src
agr-run-cases --no-llm --memory-graph --cases evals/datasets/poc_cases.jsonl \
  --out /tmp/agr-review-poc --run-name poc
agr-run-cases --no-llm --memory-graph --enable-triage \
  --cases evals/datasets/poc_cases.jsonl --out /tmp/agr-review-triage --run-name poc-triage
agr-run-cases --no-llm --memory-graph --cases evals/datasets/g2_all.jsonl \
  --seed-triples data/processed/pilot_triples.jsonl --out /tmp/agr-review-g2 --run-name g2
python scripts/check_eval_floor.py /tmp/agr-review-g2/poc_accuracy.json --min-correct 196 --total 200
python scripts/audit_gold.py evals/datasets/g2_all.jsonl --triples data/processed/pilot_triples.jsonl
```

两个 probe 复用 G2 命令的 pilot triples，分别替换 cases/output/run-name。
配对命令为 `scripts/eval_compare.py BASE.jsonl CANDIDATE.jsonl --cases
evals/datasets/g2_all.jsonl --json paired.json --fail-on-worse`。所有数据/配置来源 hash
和本次实际参数都在 JSON 证据中。

## 路由与 socket 工具的证据边界

[`routing-dev.json`](assets/triage-bench-ops/routing-dev.json) 只跑 development：
215 题 = 111 multi-hop + 98 single-hop + 6 chitchat。路由与草稿标签一致 169/215，
false-fast 0/111。全部标签为 `draft_auto`，**答案正确性测量覆盖率为 0**。
有潜在有害误路由但缺少成对 correctness 时，count/rate 明确保留 unknown；结构上无
候选时的零值也不证明答案正确。Heldout 195 题未用于本轮执行/调参，尚无独立人工
标注和一致性数据；两份草稿都未满足 L-10 类别和数量要求。流程见
[ANNOTATION_SPEC §9](../../evals/datasets/ANNOTATION_SPEC.md)。

最终普通 offline API 以新 runtime 和 60s 总上限启动，运行
[`tier-load-offline.json`](assets/triage-bench-ops/tier-load-offline.json)：
12 请求、并发 2、JSON/SSE 各 6、0 failure、0 cache hit；4 个初始 fast，最终均 deep。
SSE 首进度 P95/max 为 12ms。`live:false`，所有 SLO verdict 都是 `not_executed`。
这是 socket 工具和离线服务连通性验证，不包含模型、Neo4j/Qdrant 或公共 QA 压测。

生产验收应分别报告 requested mode、initial route、final tier、engine 和缓存命中。
**fast P95 <8s 的口径是初始 fast（含自动升级）**；另列所有 fast 偏好请求，不能将
直接路由 deep 的复杂问题混作已通过 fast SLO。Deep 30–60s 是预算范围，默认总上限
60s，没有人为最低等待；首次实际进度目标 <2s。真实负载下仍需另行验收。

## 双入口浏览器验证

使用本地 Chromium、真实 Console API key 和 Product 登录，隔离 runtime 与测试租户。
[工作流](assets/triage-bench-ops/browser-workflows.json)、
[转换](assets/triage-bench-ops/browser-chat.json)、
[状态检查](assets/triage-bench-ops/browser-states.json) 均为双入口 passed。

- 真实上传、文档/chunk 选择、草稿在刷新/切换时保留、保存、disable 后检索排除、enable。
- 真实并行编辑触发 revision conflict，草稿保留，显式读取最新版；从原文件 reparse
  覆盖手动修改；检索命中跳转回 chunk；命名删除更新列表。
- 模态框含文档名，键盘 Escape 关闭并把焦点还给触发按钮。
- 旧 auto/agentic/plan_confirm 偏好迁移、模式持久化；转换双击只产出一个子回答，
  原回答保留，两条结果经真正页面 reload 仍存在；缺失源记录显示未验证的新 deep。
- loading/stale、无搜索匹配、403/503、graph 部分失败、rerank fallback、未知分数、
  read-only/未部署 capabilities，以及 390px 表格键盘横向滚动和页面无外溢。

转换的初始 fast 答案使用**明确标记的本地 scripted provider**，仅替代一个合成问题的
Fast synthesis 输入；检索、citation gate、SSE、audit、持久转换与后续 offline deep
均是真实服务。默认离线答案规则在该 chunk-only 问题上返回 partial，按策略应升级，
因此没有为截图修改生产策略或启发式。403/503、部分失败和 capability 状态通过浏览器
fetch 拦截注入；它们验证 UI 呈现，后端权限/故障契约由单测验证。

### 视觉检查与例外

沿用“推理笔记本”品牌、字体、light/dark token、vendor 图标和无构建 Vue runtime，
没有重新抽取品牌方向或引入依赖。文档页回答“哪份资料正在服务、哪个 chunk 需要修改”；
检索页回答“每个通道找到了什么，融合和重排如何改变名次”。产品自己的视觉元素是
文档 breadcrumb、revision/索引阶段和三阶段证据比较。

1440/768/390 × 两主题 × 两入口 × 文档/检索，共 **24 主截图 +16 滚动截图**逐张查看。
[Browser inspection](assets/triage-bench-ops/browser-inspection.json) 为 0 FAIL、0 JS
console error、无外层页面横向溢出。宽屏同时看到 raw、RRF、rerank 的初始行；编辑器
修复共享 textarea 样式覆盖导致的过矮区域，toolbar 不再挤掉列表。
表格数值右对齐；零命中与 unavailable 区分，缺失分数用 `—`；窄屏保留有标签的
内部滚动区域和键盘焦点。

允许的检查项：4 个 `panel-void` WARN 是桌面并排通道中真实 unavailable/无结果面板，
保留该通道的位置使缺失能力可见；app lint 的 1 个 shadow WARN 只用于实际确认模态框。
原品牌 palette/type 是计划要求的保留项。画面没有虚构运营统计；测试文档
“设备交接流程.md”“维修响应约定.md”“企业示例.md”“管理层示例.md”只存在隔离 runtime，
产品中呈现的是用户自己的文档，无需替换代码中的样例数据。

全部已审截图及 hash 见 [screenshots.json](assets/triage-bench-ops/screenshots.json)，
选取 23 张纳入仓库，包含两入口/主题/尺寸、转换与错误状态。例如：

| 页面 | 证据 |
| --- | --- |
| Console 文档 / 桌面 light | [截图](assets/triage-bench-ops/screenshots/console-documents-light-1440.jpg) |
| Product 检索 / 桌面 dark | [截图](assets/triage-bench-ops/screenshots/product-retrieval-dark-1440.jpg) |
| Product 检索 / 768px | [截图](assets/triage-bench-ops/screenshots/product-retrieval-light-768.jpg) |
| Console 文档 / 390px dark | [截图](assets/triage-bench-ops/screenshots/console-documents-dark-390-scroll-1.jpg) |
| Product 转换并保留父答案 | [截图](assets/triage-bench-ops/screenshots/product-linked.jpg) |
| Console 缺失来源 fallback | [截图](assets/triage-bench-ops/screenshots/console-missing-source.jpg) |
| 部分失败 / 权限 / 只读 | [部分失败](assets/triage-bench-ops/screenshots/console-partial.jpg)、[权限](assets/triage-bench-ops/screenshots/product-permission.jpg)、[只读](assets/triage-bench-ops/screenshots/product-readonly.jpg) |

## 公共报告与后续验收

完整命令和冻结项见 [public README](../../evals/public/README.md)。最后填写 implementation
与 artifact pins 后，离线 fixture 完成 preflight/freeze/plan/prepare/run/resume/report：
180 completed，恢复时 180 skipped；[结果](assets/triage-bench-ops/fixture-contract.json)。
已核验上游发布题号、scorer 夹具与三个 corpus hash；外部环境只有锁文件，未安装/执行。
已生成并纳入仓库的 [final 报告](../../evals/public/reports/hipporag2-final-v1/report.md)、
[B-00](../../evals/public/reports/b00-spike-v1/spike.json) 和
[B-10](../../evals/public/reports/hipporag2-final-v1/promotion.json) 均明确 Not Executed。

尚缺证据：独立 dev 数据与许可审核、模型 revision/实际服务、硬件并发与有日期的价格、
B-12 金额/token ceiling、B-00/pilot/final 与 B-10 预声明门槛、独立人工路由标注/一致性、
live SLO、真实共享 worker/Neo4j/Qdrant 迁移及恢复演练。5a schema-v2 首次启动迁移前须按
RUNBOOK 停旧 writers 并备份；5b 并发阶段继续延期。上述项目保持在 IMPORTANT 台账开放，
不影响本次离线工程证据的可复现性，也不被这些证据自动关闭。
