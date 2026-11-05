# 公共评测操作与当前状态

六系统 runner、来源冻结、官方评分兼容、逐次账本、恢复、费用门禁和报告已实现。
**公共 head-to-head、B-00 spike、pilot、final、live SLO 与 B-10 晋升均为 Not Executed。**
本次只运行微型离线契约夹具；需求登记表保持 opt-in。工程结果见
[本次验证](../../docs/reviews/TRIAGE_BENCH_OPS.md)，验收要求见
[实施计划](../../plan/workstreams/triage-bench-ops.md)。

| 产物 | 当前状态 |
| --- | --- |
| [最终比较报告](reports/hipporag2-final-v1/report.md) / [JSON](reports/hipporag2-final-v1/report.json) | 六系统 × 三数据集 × 三 seeds；所有测量 Not Executed |
| [B-00 报告](reports/b00-spike-v1/report.md) / [可行性与决策](reports/b00-spike-v1/spike.json) | Not Executed；没有推断 continue/revise/rescope 决策 |
| [B-10 晋升](reports/hipporag2-final-v1/promotion.json) | Not Executed；阈值、公共结果、人工审核与 live 证据 Pending |
| [Final preflight](reports/hipporag2-final-v1/preflight.json) / [Spike preflight](reports/b00-spike-v1/preflight.json) | 明确列出尚缺的数据、模型、成本和运行环境 |
| [上游核验](protocol/upstream.json) | 源码、scorer、发布题号和语料转换已核验；未运行公共 QA |

## 协议与隔离

使用 [HippoRAG 2 发布仓库](https://github.com/OSU-NLP-Group/HippoRAG) 的固定修订
`d5c8329422e0a0b834a15874545cb6a74b4f9b26`。发布题号各 1000 个，保存在
[`protocol/final_ids/`](protocol/final_ids/)；评分使用该修订的 QA EM/F1 口径，
13 个上游函数夹具验证规范化、别名和边界行为。语料转换结果如下，完整 SHA256 见上游核验和 manifest。

| 数据集 | Canonical passages | 转换问题 |
| --- | ---: | ---: |
| HotpotQA | 9811 | 0 |
| 2WikiMultihopQA | 6119 | 0 |
| MuSiQue | 11656 | 0 |

各数据集的使用许可仍需单独核验；仓库代码的 MIT 许可不能替代数据集许可。
独立 development 问题和语料尚未冻结。`freeze` 验证来源 allowlist、文件 hash、发布题号、
canonical corpus hash、dev/final 不相交和 split 大小；gold 只进入 evaluator，查询适配器
只接收问题与输入 ID。公共语料放在被忽略的 `evals/public/data/`，索引与账本放在
`evals/public/work/`，禁止导入本地文档或 demo seed。不要拿 final 题调参数。

| Arm | 实现与边界 |
| --- | --- |
| `pure_vector` | 固定 embedding、上下文限额和共享 reader |
| `vector_rerank` | 相同向量召回，再使用固定重排器 |
| `lightrag` | 固定修订 `aaebfe1bb8d55deb6a4304d357a3bf4c92fcd40a`，原生 hybrid 模式 |
| `hipporag2` | 上述固定修订，原生 `rag_qa` 模式 |
| `ag_single_tier` | AG 深度流程，register 关闭 |
| `ag_registry` | 相同 AG 索引、模型、预算和 reader，仅开启 register |

外部环境各自使用 [`envs/lightrag/`](envs/lightrag/) 和
[`envs/hipporag2/`](envs/hipporag2/) 的 `pyproject.toml` / `uv.lock`。
锁文件已生成，外部包尚未安装或运行；不会加入主项目依赖。原生包装器接入 provider
用量与每请求 quota，prepared 文件存储当前要求 `workers: 1`。
固定来源不等于原生包集成已通过，仍需在获准的 smoke/pilot 中验证。

## 可直接运行的离线契约

从仓库根目录、已有 `.venv` 中运行。以下 manifest 明确使用微型数据和 stub provider，
无需 API Key、Docker 或外部环境。

```bash
export PYTHONPATH=src
PUBLIC_FIXTURE=tests/fixtures/public_bench/manifest_fixture.yaml
.venv/bin/python -m agentic_graphrag.eval.public --manifest "$PUBLIC_FIXTURE" preflight
.venv/bin/python -m agentic_graphrag.eval.public --manifest "$PUBLIC_FIXTURE" freeze
.venv/bin/python -m agentic_graphrag.eval.public --manifest "$PUBLIC_FIXTURE" plan
.venv/bin/python -m agentic_graphrag.eval.public --manifest "$PUBLIC_FIXTURE" prepare
.venv/bin/python -m agentic_graphrag.eval.public --manifest "$PUBLIC_FIXTURE" run
.venv/bin/python -m agentic_graphrag.eval.public --manifest "$PUBLIC_FIXTURE" resume
.venv/bin/python -m agentic_graphrag.eval.public --manifest "$PUBLIC_FIXTURE" report
```

本次实际结果：180 trials 完成，紧接着 `resume` 为 completed=0、skipped=180。
这只验证 runner 协议，不代表 LightRAG/HippoRAG 原生运行或公共准确率。
输出在 `evals/public/work/results/fixture-contract/`。同一 run 的 manifest / 实现 / 输入
身份不可变；若代码更新使旧产物校验失败，应归档这两个专属 `fixture-contract` 工作目录，
或复制 manifest 并更换 run ID、workspace、results 和 namespace，保留原账本供检查。

## 公共执行前需要填写的配置

[`hipporag.yaml`](../../configs/benchmarks/hipporag.yaml) 和
[`spike_b00.yaml`](../../configs/benchmarks/spike_b00.yaml) 已填入上游修订、来源/语料 hash、
外部 lock hash、Python implementation SHA256 和 26 个配置/提示词/协议产物 hash。
它们仍有以下明确 Pending 项：

- 独立 dev 问题、dev corpus、对应大小/hash、数据集许可。
- 实际部署的模型 revision、embedding dimensions、重排端点；模型 ID 本身不是 revision。
- 外部隔离环境安装与 smoke、真实硬件/并发声明、可用 provider 凭据。
- 有日期、来源和币种的价格；B-12 金额及 provider-token 上限。
- B-00 实测成本与 schema/graph coverage、pilot 决策；B-10 预声明阈值、日期和来源。

`preflight` 只读，缺项退出 2 并输出 blockers。`prepare/run/resume` 对公共 manifest
同时要求 `--live` 和完整 preflight；`--live` 不会跳过门禁。已发布 final 模板可在缺少
dev 数据时生成：

```bash
.venv/bin/python -m agentic_graphrag.eval.public \
  --manifest configs/benchmarks/hipporag.yaml preflight
.venv/bin/python -m agentic_graphrag.eval.public \
  --manifest configs/benchmarks/hipporag.yaml report --template
```

以下是后续获准 live 执行时的顺序，本次未执行：安装各外部环境的 `uv sync --locked`；
补齐 manifest 后 `preflight → freeze → plan → prepare --live → run --live`；
中断后用相同 manifest `resume --live`。改变参数需新 run，不能覆盖旧证据。
先完成 B-00 和 pilot，再运行 final；报告保留中止、失败、未知支出和降级后的真实规模。

## 费用、报告与晋升

query 与 indexing 用量分开；AG 两臂共享索引但不重复计索引费用。每次尝试的 provider
回执和未完成请求保留在账本中，超时/中断的未知费用不会补成零。答案、检索、跨 trial
completion replay 和原生 query cache 禁用，查询内去重保留。运行顺序由 manifest
固定为随机 blocks，seeds 和重试策略也属于 run 身份。

`estimate --unit-costs PATH` 从 spike/pilot 实测均值外推；JSON 形状见
[`UnitCosts`](../../src/agentic_graphrag/eval/public/estimate.py)，未知值用 null。
预算不足时按计划声明的 step-down 顺序选择规模，不能静默丢掉比较臂。
`spike-report --decision continue|revise_schema|rescope` 记录人工决定；
`promotion --evidence PATH` 验证固定 hash 的 live-load 与人工审核证据，格式见
[`PromotionEvidence`](../../src/agentic_graphrag/eval/public/promotion_evidence.py)。
这几个命令要求已冻结的数据；尚未执行的提交模板由纯 `spike_report` /
`promotion_report` 函数对空记录生成。

报告包含 unconditional/selective EM/F1 与 coverage、contain、召回和证据对齐、
P50/P95、超时/错误、token/金额测量覆盖率、逐 seed 结果和方差、按题聚类 bootstrap
及配对 AG 检验。Not Executed 与执行后的未知指标分开呈现；未测指标不计作胜出。
只有 B-10 的统计、成本、上下文召回、误解决率、live 延迟与人工检查全部满足，
才可另行决定 register 默认值。当前没有这项证据，也没有修改默认值。
