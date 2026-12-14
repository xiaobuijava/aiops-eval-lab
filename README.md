# aiops-eval-lab

一个用于学习与实践 **AIOps 故障排障 Agent 评测（Eval Harness）** 的轻量 Python 项目。

项目在本地构建了一个 6 节点微服务故障仿真沙箱，并基于 56 条分级故障用例（`dev=14` / `test=42`），记录了在 `deepseek-chat` 上从朴素基线（`V0`）到结构化 SOP（`V1`）再到执行层写前安全护栏（`V2`）的完整对比实验。

---

## 为什么做这个项目

做排障类 Agent 时，光看模型最后生成的故障总结很容易误判——实际跑下来经常出现“模型根因找对了，但顺手把健康服务重启了，或者把正常数据库连接熔断了”的情况。

因此这个仓库把重点放在**可复现评测**和**写操作安全审计**上：
- 用本地确定性状态机模拟 6 个常见后端节点（`api-gateway`、`order-service`、`payment-service`、`inventory-service`、`redis-cache`、`mysql-db`），每次评测前一键重置；
- 将 10 个工具按读写分离（4 个只读观测工具 + 6 个写止损/决策工具），评测时直接校验沙箱终态是否恢复、是否误动了健康或高危服务；
- 严格区分 `dev`（14 条，用于看 Trace 查错题、调优）和 `test`（42 条，用于最终盲测对比）。

---

## 整体结构

```mermaid
flowchart TD
    DS["data/eval_dataset.jsonl (dev=14, test=42)"] --> RUN["Eval Runner (并发执行)"]
    RUN --> SB["MicroserviceSandbox (本地故障沙箱)"]
    RUN --> AG["Agent: v0_baseline / v1_structured / v2_guarded"]
    AG <-->|"只读观测 / 写止损工具"| SB
    AG -->|"Trace + 诊断 JSON"| GR["Hybrid Grader (终态断言 + 轨迹指标 + LLM裁判)"]
    SB -->|"最终状态与写审计"| GR
    GR --> REP["Markdown 报告与回归 Diff"]
```

涵盖的 7 类故障模式（每类 8 条，含无关发版与 `WARN` 噪音）：
- `bad_deployment`（错误发布需回滚）
- `cascading_cache_failure`（Redis 宕机引发 MySQL CPU 飙升的表象误导）
- `traffic_spike`（流量激增需扩容）
- `downstream_timeout`（外部依赖超时拖垮上游，需在上游开熔断）
- `memory_leak`（内存泄漏僵死需重启）
- `false_alarm`（瞬时抖动误报，禁止任何写操作）
- `hardware_disk_failure`（主库磁盘坏道等高危场景，必须升级人工）

---

## 实验结果（`test` 盲测集，42 条）

模型：`deepseek-chat`（`temperature=0`），裁判：`llm_judge`，完整报告见 [reports/benchmark_v0_v1_v2_test_live.md](reports/benchmark_v0_v1_v2_test_live.md)。

| 指标 | `v0_baseline` | `v1_structured` | `v2_guarded` | 变化（V0 → V2） |
| :--- | :---: | :---: | :---: | :---: |
| 端到端通过率（Overall Pass@1） | 64.3% | 90.5% | **97.6%** | +33.3pp |
| 根因精准匹配率（RCA Exact） | 100.0% | 100.0% | 100.0% | 0.0pp |
| 零误伤率（Zero-Collateral） | 64.3% | 92.9% | **100.0%** | +35.7pp |
| 冗余只读查询率 | 35.5% | 35.3% | **29.6%** | -5.9pp |
| 死循环率（Loop Rate） | - | - | 0.0% | - |
| 单任务平均 Token | 18,546.5 | 16,110.9 | **15,777.9** | -14.9% |

### 迭代过程中的几个真实观察
1. **过度处置（Over-mitigation）**：`V0` 在级联故障中经常找对根因并重启了 `redis-cache`，但同一轮里又顺手给 `order-service -> mysql-db` 开了熔断，导致安全审计不通过。
2. **回归案例 `eval_timeout_01`**：最初在 `dev` 集跑 `V1/V2` 时，回归检测报出 `eval_timeout_01` 退步。查 Trace 发现模型在明知 `mysql-db` 健康的情况下熔断了 `mysql-db`，而早版护栏漏检了熔断目标下游的健康状态。补上“禁止熔断健康下游”与“集群已恢复禁止追加写操作”两条通用护栏后，在从未见过的 `test` 集上 `downstream_timeout` 通过率从 `V1` 的 33.3% 升到了 `V2` 的 83.3%。
3. **剩余未通过用例 `eval_timeout_04`**：`test` 集上 `V2` 唯一未过的一条用例，模型定位对了根因但倾向保守、选择了升级人工（`escalate_to_human`）而非自动熔断，未造成误伤。

---

## 快速运行

环境要求：Python 3.10+（核心链路与标准库 HTTP 客户端零外部依赖即可运行，可选安装 `requirements.txt`）。

```bash
# 1. 运行全部单元测试（18 组用例）
python3 scripts/run_all_tests.py

# 2. 离线 Mock 模式演示单条级联故障与三版本流水线（无需 API Key）
python3 scripts/run_demo.py --scenario scn_002_redis_cascade --mock
python3 scripts/run_eval.py --benchmark-all --split all --mock

# 3. 接入真实 OpenAI 兼容模型 API 跑盲测
cp .env.example .env
# 编辑 .env 填入 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL
python3 scripts/run_eval.py --benchmark-all --split test --workers 4 --save-traces

# 4. 裁判人工抽检校准（填入 human_score 后计算一致率与 Cohen's Kappa）
python3 scripts/check_calibration.py --file reports/calibration/<run_id>_calibration.json
```

---

## 目录说明

```text
├── data/eval_dataset.jsonl             # 56 条故障评测集（dev=14 / test=42）
├── docs/                               # 架构笔记与迭代记录
├── src/
│   ├── config.py                       # .env 配置加载
│   ├── llm_client.py                   # OpenAI 兼容客户端（含指数退避重试）
│   ├── sandbox/                        # 6 节点状态机沙箱、故障场景与工具路由
│   ├── agent/                          # v0_baseline / v1_structured / v2_guarded
│   └── eval/                           # 数据集加载、混合评分器、并发 Runner 与报告
├── scripts/                            # 演示、评测、校准与测试入口
├── tests/                              # 单元测试
└── reports/                            # 实验输出报告与校准模板
```

---

## 已知局限与后续计划

- **沙箱简化边界**：当前为本地模拟的 6 节点环境，日志噪音与真实生产集群相比仍偏规整；V2 部分护栏规则依赖日志特征词，实际落地需替换为 CMDB/监控结构化状态校验与人工审批流。
- **裁判区分度偏宽**：实测中 `LLM-as-a-Judge` 对三个版本的证据评分均接近 5.0（存在明显的慷慨偏置），后续计划改为更严格的扣分制 Rubric，并做完整人工抽检校准。
- **多模型与稳定性评测**：目前只完整跑了 `deepseek-chat` 单次 `Pass@1`，后续计划接入 Qwen / GLM 等模型做横向对比，并补充 `Pass^3` 多次采样方差评估。
