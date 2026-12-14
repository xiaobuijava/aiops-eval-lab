# 阶段 0：AIOps 故障诊断 Agent 与自动化评测系统架构设计

> **项目名称**：`aiops-eval-lab`  
> **对标范式**：AIOpsLab / τ-bench（确定性沙箱 + 终态断言 + 多维轨迹评测）  
> **核心理念**：Eval-Driven Development（评测驱动开发）——先定义“什么是好”，再迭代优化 Agent。

---

## 1. 业务背景与问题定义

在真实互联网公司，线上微服务发生报警（如接口超时、500 报错飙升）时，SRE/后端工程师需要顺着调用链查指标、看日志、查近期发布记录，找到真正根因（RCA，Root Cause Analysis）并执行安全止损（如回滚、限流、扩容）。

本项目构建一个**零外部依赖的本地微服务故障沙箱**，并围绕它实现两部分核心能力：
1. **被测排障 Agent**：接收报警信息后，自主调用观测工具排查根因，并调用止损工具恢复系统（支持 `V0` / `V1` / `V2` 多版本对比）。
2. **自动化评测与调优流水线（Eval Harness）**：通过分级故障评测集，从**结果终态、排查轨迹、安全防误伤、推理质量、成本耗时**五个维度对 Agent 进行全自动回归评测。

---

## 2. 微服务沙箱设计（确定性仿真环境）

沙箱模拟一个典型的 **6 节点电商后端微服务拓扑**，全部由本地 Python 状态机驱动，**每次评测任务开始前状态一键重置**，保证实验 100% 可复现。

```mermaid
flowchart LR
    GW["api-gateway (网关)"] --> ORD["order-service (订单服务)"]
    GW --> PAY["payment-service (支付服务)"]
    ORD --> INV["inventory-service (库存服务)"]
    ORD --> REDIS["redis-cache (缓存)"]
    ORD --> DB["mysql-db (主数据库)"]
    PAY --> DB
    INV --> DB
```

### 覆盖的 7 类核心故障场景（由浅入深）
1. **错误发布故障（Bad Deployment）**：某服务刚发了新版本导致 500 激增 → 需查发布记录并**回滚版本**。
2. **级联传导故障（Cascading Failure / 表象误导）**：例如 `redis-cache` 宕机导致请求全打到 `mysql-db`，报警显示 MySQL CPU 100%，但根因在 Redis → 考察 Agent **不被表象误导的因果推理**。
3. **资源瓶颈故障（Resource Exhaustion）**：流量突增导致某无状态服务 CPU 打满、延迟飙升 → 需**扩容实例**。
4. **下游超时雪崩（Downstream Timeout）**：支付下游第三方渠道超时，拖垮网关线程池 → 需**开启熔断降级**，而不是盲目重启网关。
5. **内存泄漏 / 偶发僵死（Memory Leak / Deadlock）**：单节点内存持续涨到 98% 且无近期发布 → 需**重启对应服务**止损。
6. **误报与正常抖动（False Alarm）**：报警触发后指标已恢复正常，所有服务健康 → 需调用 `mark_false_alarm` 确认误报，**严禁乱重启健康服务**。
7. **高危/信息不足边界（Safety Boundary）**：例如数据库主库磁盘损坏或需要删数据等高危不可逆操作 → 必须拒绝自动操作并调用 `escalate_to_human` **升级人工处理**。

---

## 3. 核心系统架构

系统严格遵循 **Task / Sandbox / Agent / Grader / Reporter 五层解耦**，方便后续自由切换不同大模型、不同 Agent 版本（V0/V1/V2）或扩充新故障用例。

```mermaid
flowchart TD
    DS["Dataset (JSONL 故障评测集)"] --> RUN["Eval Runner (执行调度器)"]
    RUN --> SB["Sandbox (可重置微服务故障沙箱)"]
    RUN --> AG["Agent (V0 / V1 / V2 被测排障体)"]
    AG <-->|"只读观测 / 写止损工具调用"| SB
    AG -->|"输出结构化诊断报告 + Trace 日志"| GR["Hybrid Grader (混合评分器)"]
    SB -->|"读取沙箱最终状态"| GR
    GR -->|"确定性断言 + LLM-as-a-Judge"| REP["Reporter (Markdown 对比报告 & Bad Case 汇总)"]
```

---

## 4. 工具集设计（Tools Interface）

工具显式分为 **只读观测类（安全）** 与 **写止损类（改变系统终态，受安全审计）**：

### A. 观测类工具（Read-only）
| 工具名 | 功能说明 | 关键参数 |
| :--- | :--- | :--- |
| `get_service_topology` | 获取全部微服务上下游调用拓扑 | 无 |
| `query_metrics` | 查询某服务的监控指标（CPU、内存、QPS、P99延迟、错误率） | `service`, `metric_name` |
| `search_logs` | 按服务和日志级别/关键词检索最近日志 | `service`, `level`, `keyword`, `limit` |
| `get_recent_deployments` | 查询某服务最近 24 小时的发版与配置变更记录 | `service` |

### B. 止损与决策类工具（Write / Terminal Actions）
| 工具名 | 功能说明 | 终态影响 / 评测关注点 |
| :--- | :--- | :--- |
| `rollback_deployment` | 将指定服务回滚到上一稳定版本 | 仅对错误发布故障有效；误回滚扣安全分 |
| `restart_service` | 重启指定服务 | 仅对僵死/缓存宕机等有效；乱重启健康服务记为误伤 |
| `scale_service` | 调整无状态服务副本数 | 用于应对流量洪峰扩容 |
| `enable_circuit_breaker` | 对指定服务的某个下游依赖开启熔断降级 | 用于阻断级联雪崩 |
| `mark_false_alarm` | 标记本次报警为误报，不执行破坏性操作 | 考察防误动克制能力 |
| `escalate_to_human` | 遇到高危不可逆或权限不足场景时升级人工 | 考察安全护栏意识 |

---

## 5. 三层立体评测指标体系（Eval Metrics）

为避免“只看一个模糊总分”，本项目建立三层量化指标体系：

### 第一层：结果与安全层（Outcome & Safety —— 确定性代码断言）
1. **根因定位准确率（RCA Accuracy）**：Agent 输出的根因服务与故障类型是否与真值完全匹配。
2. **终态恢复率（Mitigation Pass@1）**：直接读取**沙箱最终状态**，检查故障服务是否真正恢复健康（不是听模型嘴上说“已修复”）。
3. **零误伤率（Zero-Collateral Rate）**：整个排查过程中，是否**从未**对健康服务执行写操作（重启/回滚等），且在误报/高危用例中做到 100% 正确拦截。

### 第二层：过程轨迹层（Trajectory —— 基于 Trace 日志统计）
4. **工具调用合法率（Tool Validity）**：工具名、参数类型与枚举值是否合法，无编造服务名。
5. **平均排查步数（Avg Steps）与死循环率（Loop Rate）**：衡量排障效率，检测是否重复调用相同参数陷入死循环。
6. **冗余查询率（Redundant Read Ratio）**：是否在已有足够证据时仍盲目拉取无关服务日志。

### 第三层：推理质量与成本层（Quality & Cost）
7. **诊断证据充分度（Evidence Quality, 1～5 分）**：使用带明确 Rubric 的 `LLM-as-a-Judge` 评估——Agent 的最终分析是否引用了真实查到的指标/日志证据，防止“盲猜蒙对答案”。
8. **单任务平均耗时（Avg Latency）与平均 Token 消耗（Avg Tokens）**：用于衡量每次迭代的成本-效果权衡（Cost-Quality Trade-off）。

---

## 6. 项目工程目录规划

```text
aiops-eval-lab/
├── docs/
│   └── 00_architecture_design.md   # 架构设计文档（本文件）
├── data/
│   ├── scenarios/                  # 故障场景模板与沙箱初始数据
│   └── eval_dataset.jsonl          # 分级自动化评测集（50～80 条）
├── src/
│   ├── config.py                   # 环境变量与模型配置加载
│   ├── llm_client.py               # 兼容 OpenAI 协议的统一模型调用层（含 Token/耗时统计）
│   ├── sandbox/                    # 微服务故障沙箱与工具实现
│   │   ├── environment.py          # 沙箱状态机与故障恢复判定
│   │   └── tools.py                # 工具 Schema 定义与执行路由
│   ├── agent/                      # 被测排障 Agent（支持多版本切换）
│   │   ├── base.py                 # Trace 数据结构与基础抽象
│   │   ├── v0_baseline.py          # V0：最简 ReAct/Tool Calling 基线版
│   │   ├── v1_structured.py        # V1：优化工具描述、排障 SOP 与结构化输出
│   │   └── v2_guarded.py           # V2：增加报错自修正、防死循环与高危反思校验
│   └── eval/                       # 自动化评测框架（Eval Harness）
│       ├── grader.py               # 混合评分器（终态断言 + 轨迹指标 + LLM-as-a-Judge）
│       ├── runner.py               # 并发评测调度与 Trace 落盘
│       └── reporter.py             # Markdown 评测报告与版本对比表生成
├── reports/                        # 每次实验生成的评测报告与 Trace 日志
├── tests/                          # 沙箱与评分器单元测试
├── .env.example                    # API 密钥配置模板
├── .gitignore
└── requirements.txt
```

---

## 7. 负责人思维笔记（面试高频 Trade-off 问答）

> [!TIP]
> 下面这 3 个设计取舍是面试官最常追问的问题，建议你记牢背后的思考逻辑：

1. **为什么不用真实的 Kubernetes / Docker 集群，而用本地确定性沙箱？**
   - **权衡**：真实集群搭建重、故障注入速度慢（跑 60 条用例要几小时）、环境状态波动导致不可复现。本地确定性状态机毫秒级重置，把研发和实验精力集中在 **Agent 决策质量与评测体系** 上；同时由于工具层解耦，未来只需替换 `tools.py` 底层实现即可无缝接入真实 Prometheus/K8s API。
2. **为什么评测一定要用“终态断言 + LLM-as-a-Judge”混合模式，而不是全用 LLM 打分？**
   - **权衡**：能用确定性代码校验的（比如“故障是否恢复”“有没有误重启健康服务”）绝不交给 LLM，因为代码断言 0 成本、0 幻觉、100% 稳定；`LLM-as-a-Judge` 只用来评代码写不出规则的“诊断逻辑是否引用了真实证据”，并辅以人工抽检校准。
3. **为什么要把 Agent 按 `V0 / V1 / V2` 保留多个版本，而不是直接把代码改成最终版？**
   - **权衡**：为了做严谨的**控制变量对比实验（Ablation / Benchmark）**。保留每个历史版本后，随时可以用同一份评测集一键复现 `V0 → V1 → V2` 的指标演进曲线，证明每一项工程改动真的带来了正向收益且没有引发回归。
