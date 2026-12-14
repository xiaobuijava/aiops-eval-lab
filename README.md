# AIOps Eval Lab：微服务故障诊断 Agent 与自动化评测调优平台

> 对标 **AIOpsLab / τ-bench** 范式，从 0 实现的轻量可控 **AIOps 排障 Agent + 确定性故障沙箱 + 三层自动化评测框架（Eval Harness）**。  
> 核心理念：**Eval-Driven Development（评测驱动开发）**——用确定性终态断言、安全误伤审计、过程轨迹指标与 `LLM-as-a-Judge` 驱动 `V0 → V1 → V2` 控制变量迭代优化。

---

## 核心工程亮点

- **零外部依赖确定性微服务沙箱**：在本地仿真 6 节点电商后端微服务拓扑（网关、订单、支付、库存、Redis、MySQL），支持 **7 类真实故障模式**（错误发布、级联缓存击穿表象误导、流量洪峰、下游外部超时雪崩、内存泄漏、监控误报、主库硬件磁盘坏道）与毫秒级 `reset()` 状态重置。
- **56 条分级标准评测集（`dev=14 / test=42`）**：每类故障均匀覆盖 8 条变体，主动注入无关发版记录与无害 `WARN` 噪音，防止 Agent 针对简单规则过拟合。
- **三层立体混合评分器（Hybrid Grader）**：
  1. **结果与安全层（确定性代码断言）**：根因精准匹配（RCA Exact）、沙箱终态恢复率（Pass@1）、**零误伤率（Zero-Collateral Rate）**；
  2. **轨迹过程层（Trace 统计）**：工具调用合法率、冗余只读查询率、平均步数、死循环率；
  3. **质量与成本层**：带 1～5 分 Rubric 的 `LLM-as-a-Judge` 证据充分度评分（配套人工抽检 `Cohen's Kappa` 一致性校准工具）+ Token/耗时统计。
- **控制变量演进（`V0 → V1 → V2`）与自动化回归检测**：
  - `V0 Baseline`：原生 Tool Calling 最小可用基线；
  - `V1 Structured`：预注入服务拓扑 + 排障 SOP 决策矩阵（降低冗余查询与级联误判）；
  - `V2 Guarded`：在执行引擎层叠加 **5 条确定性写前安全护栏（Pre-Write Guardrail）+ 重复查询短路防死循环 + 非法 JSON 自动修复**，以确定性代码守住生产安全底线。
- **零门槛可复现**：核心框架纯 Python 3.12 标准库即可运行（内置标准库 HTTP 客户端 + 带随机抖动的指数退避重试，兼容 DeepSeek / 通义千问 / 智谱 / OpenAI 等所有 OpenAI 协议模型）。

---

## 系统架构

```mermaid
flowchart TD
    DS["data/eval_dataset.jsonl (56 条分级故障评测集)"] --> RUN["Eval Runner (并发调度 + 限流)"]
    RUN --> SB["MicroserviceSandbox (6 节点可重置故障沙箱)"]
    RUN --> AG["Agent: V0 Baseline / V1 SOP / V2 Guarded"]
    AG <-->|"4 个只读观测工具 / 6 个写止损工具"| SB
    AG -->|"Trace 轨迹 + 结构化诊断报告"| GR["Hybrid Grader (终态断言 + 轨迹指标 + LLM-as-a-Judge)"]
    SB -->|"读取集群终态与写操作安全审计"| GR
    GR --> REP["Reporter (Markdown 评测看板 + 多版本回归 Diff + 人工校准模板)"]
```

---

## 30 秒快速开始

### 1. 一键运行全量单元测试（零依赖，无需 API Key）
```bash
python3 scripts/run_all_tests.py
```

### 2. 离线 Mock 模式体验全链路（零依赖，无需 API Key）
```bash
# 查看内置故障场景并演示单条级联故障排查过程
python3 scripts/run_demo.py --list
python3 scripts/run_demo.py --scenario scn_002_redis_cascade --mock

# 一键运行 V0 -> V1 -> V2 全量 56 条离线对比实验并生成 Markdown 报告
python3 scripts/run_eval.py --benchmark-all --split all --mock
```

### 3. 接入真实大模型 API 跑正式测试集（推荐）
1. 复制配置模板并填入你的模型密钥（`.env` 已加入 `.gitignore`，不会泄露）：
   ```bash
   cp .env.example .env
   ```
2. 编辑 `.env` 填入 `LLM_API_KEY`、`LLM_BASE_URL` 和 `LLM_MODEL`（支持 DeepSeek、Qwen、GLM、OpenAI 等兼容接口）。
3. 可选安装官方 SDK（不装也会自动使用内置 Python 标准库 HTTP + 指数退避重试运行）：
   ```bash
   pip install -r requirements.txt
   ```
4. 在正式测试集（`split=test`，42 条）上运行三版本控制变量对比实验：
   ```bash
   python3 scripts/run_eval.py --benchmark-all --split test --workers 4 --save-traces
   ```
5. 对 `LLM-as-a-Judge` 抽检结果做人工一致性校准（计算 Exact / ±1 一致率与 Cohen's Kappa）：
   ```bash
   python3 scripts/check_calibration.py --file reports/calibration/<run_id>_calibration.json
   ```

---

## 真实大模型盲测对比结果（`V0 → V1 → V2`）

> 以下结果基于 **`deepseek-chat`** 在从未参与调优的 **42 条正式测试集（`split=test`）** 上实测产出（共 126 次真实多轮排障 + 126 次真实 `LLM-as-a-Judge` 评分，完整报告见 [reports/benchmark_v0_v1_v2_test_live.md](reports/benchmark_v0_v1_v2_test_live.md)）：

| 核心指标 | `v0_baseline` | `v1_structured` | `v2_guarded` | 总变化（V0 → V2） |
| :--- | :---: | :---: | :---: | :---: |
| **端到端通过率（Overall Pass@1）** | 64.3% | 90.5% | **97.6%** | **+33.3pp** |
| 根因精准匹配率（RCA Exact） | 100.0% | 100.0% | **100.0%** | 0.0pp |
| **零误伤率（Zero-Collateral）** | 64.3% | 92.9% | **100.0%** | **+35.7pp** |
| 冗余只读查询率（越低越好） | 35.5% | 35.3% | **29.6%** | **-5.9pp** |
| 死循环率（Loop Rate） | - | - | **0.0%** | 彻底消除 |
| 单任务平均 Token（越低越好） | 18,546.5 | 16,110.9 | **15,777.9** | **-14.9%** |
| 净修复用例 / 剩余边界用例 | 基线 | - | **净修复 15 条** / 1 条保守升级 | 0 误伤 |

---

## 项目目录结构

```text
aiops-eval-lab/
├── docs/
│   ├── 00_architecture_design.md       # 架构设计、工具契约与 3 个核心 Trade-off
│   └── 01_iteration_ablation_notes.md  # V0 -> V1 -> V2 控制变量迭代速查表
├── data/
│   └── eval_dataset.jsonl              # 56 条标准分级故障评测集（dev=14 / test=42）
├── src/
│   ├── config.py                       # .env 配置加载（带标准库兜底）
│   ├── llm_client.py                   # 统一模型客户端（SDK/标准库双模 + 指数退避重试）
│   ├── sandbox/                        # 6 节点微服务故障沙箱、7 类场景与 10 个工具路由
│   ├── agent/                          # Base Trace + V0 Baseline / V1 SOP / V2 Guarded
│   └── eval/                           # 数据集加载、三层混合评分器、并发 Runner 与报告对比
├── scripts/
│   ├── run_demo.py                     # 单场景直观排障演示
│   ├── run_eval.py                     # 自动化评测与多版本对比 CLI
│   ├── check_calibration.py            # LLM-as-a-Judge 人工校准（Cohen's Kappa）工具
│   └── run_all_tests.py                # 零依赖全量测试入口
├── tests/                              # 覆盖沙箱、评测框架、V1/V2 护栏与重试的 17 组单测
└── reports/                            # 自动生成的评测报告、对比报告、Trace 与校准抽检表
```

---

## 设计思考与延伸阅读

- 为什么采用本地确定性沙箱而不是真实 K8s 集群？详见 [docs/00_architecture_design.md](docs/00_architecture_design.md)
- 为什么强调“Prompt 提上限，代码护栏守底线”？详见 [docs/01_iteration_ablation_notes.md](docs/01_iteration_ablation_notes.md)
