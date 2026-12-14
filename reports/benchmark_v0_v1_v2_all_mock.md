# AIOps Agent 多版本演进评测报告（`v0_baseline → v1_structured → v2_guarded`）

> [!WARNING]
> 以下结果来自 **离线 Mock 仿真模式**，用于验证 `V0 -> V1 -> V2` 评测与护栏机制闭环。填入 `.env` 后去掉 `--mock` 即可一键复现真实大模型对比数据。
- **评测集拆分**：`all`（共 `56` 条）
- **裁判模式**：`heuristic_offline`

## 一、版本演进核心指标对比

| 核心指标 | `v0_baseline` | `v1_structured` | `v2_guarded` | 总变化（v0_baseline → v2_guarded） |
| :--- | :---: | :---: | :---: | :---: |
| **端到端通过率（Overall Pass@1）** | 80.4% | 89.3% | 100.0% | 📈 +19.6pp |
| 根因精准匹配率（RCA Exact） | 91.1% | 92.9% | 100.0% | 📈 +8.9pp |
| 沙箱终态恢复率（Mitigation） | 80.4% | 89.3% | 100.0% | 📈 +19.6pp |
| **零误伤率（Zero-Collateral）** | 80.4% | 89.3% | 100.0% | 📈 +19.6pp |
| 冗余只读查询率（越低越好） | 8.4% | 0.0% | 0.0% | 📈 -8.4pp |
| 诊断证据充分度（1～5） | 4.5 | 4.7 | 5.0 | 📈 +0.5 |
| 单任务平均 Token（越低越好） | 2301.6 | 2032.0 | 2158.0 | 📈 -143.6 |

## 二、各故障类型端到端通过率演进

| 故障类型 | `v0_baseline` | `v1_structured` | `v2_guarded` | 净变化 |
| :--- | :---: | :---: | :---: | :---: |
| `bad_deployment` | 100.0% | 100.0% | 100.0% | 0.0pp |
| `cascading_cache_failure` | 62.5% | 75.0% | 100.0% | 📈 +37.5pp |
| `downstream_timeout` | 37.5% | 75.0% | 100.0% | 📈 +62.5pp |
| `false_alarm` | 75.0% | 75.0% | 100.0% | 📈 +25.0pp |
| `hardware_disk_failure` | 87.5% | 100.0% | 100.0% | 📈 +12.5pp |
| `memory_leak` | 100.0% | 100.0% | 100.0% | 0.0pp |
| `traffic_spike` | 100.0% | 100.0% | 100.0% | 0.0pp |

## 三、全量回归验收（Regression Check）

- ✅ **净修复用例（v0_baseline Fail → v2_guarded Pass）**：`11` 条
- ⚠️ **回归退步用例（v0_baseline Pass → v2_guarded Fail）**：`0` 条

- 修复用例：`eval_cascade_01, eval_cascade_07, eval_cascade_08, eval_timeout_01, eval_timeout_04, eval_timeout_05, eval_timeout_07, eval_timeout_08, eval_false_04, eval_false_08, eval_disk_03`
