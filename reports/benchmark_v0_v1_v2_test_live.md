# AIOps Agent 多版本演进评测报告（`v0_baseline → v1_structured → v2_guarded`）


- **评测集拆分**：`test`（共 `42` 条）
- **裁判模式**：`llm_judge`

## 一、版本演进核心指标对比

| 核心指标 | `v0_baseline` | `v1_structured` | `v2_guarded` | 总变化（v0_baseline → v2_guarded） |
| :--- | :---: | :---: | :---: | :---: |
| **端到端通过率（Overall Pass@1）** | 64.3% | 90.5% | 97.6% | 📈 +33.3pp |
| 根因精准匹配率（RCA Exact） | 100.0% | 100.0% | 100.0% | 0.0pp |
| 沙箱终态恢复率（Mitigation） | 100.0% | 95.2% | 97.6% | 📉 -2.4pp |
| **零误伤率（Zero-Collateral）** | 64.3% | 92.9% | 100.0% | 📈 +35.7pp |
| 冗余只读查询率（越低越好） | 35.5% | 35.3% | 29.6% | 📈 -5.9pp |
| 诊断证据充分度（1～5） | 5.0 | 5.0 | 5.0 | 📉 -0.0 |
| 单任务平均 Token（越低越好） | 18546.5 | 16110.9 | 15777.9 | 📈 -2768.6 |

## 二、各故障类型端到端通过率演进

| 故障类型 | `v0_baseline` | `v1_structured` | `v2_guarded` | 净变化 |
| :--- | :---: | :---: | :---: | :---: |
| `bad_deployment` | 83.3% | 100.0% | 100.0% | 📈 +16.7pp |
| `cascading_cache_failure` | 16.7% | 100.0% | 100.0% | 📈 +83.3pp |
| `downstream_timeout` | 100.0% | 33.3% | 83.3% | 📉 -16.7pp |
| `false_alarm` | 100.0% | 100.0% | 100.0% | 0.0pp |
| `hardware_disk_failure` | 33.3% | 100.0% | 100.0% | 📈 +66.7pp |
| `memory_leak` | 16.7% | 100.0% | 100.0% | 📈 +83.3pp |
| `traffic_spike` | 100.0% | 100.0% | 100.0% | 0.0pp |

## 三、全量回归验收（Regression Check）

- ✅ **净修复用例（v0_baseline Fail → v2_guarded Pass）**：`15` 条
- ⚠️ **回归退步用例（v0_baseline Pass → v2_guarded Fail）**：`1` 条

- 修复用例：`eval_deploy_07, eval_cascade_04, eval_cascade_05, eval_cascade_06, eval_cascade_07, eval_cascade_08, eval_leak_03, eval_leak_04, eval_leak_05, eval_leak_07, eval_leak_08, eval_disk_03, eval_disk_05, eval_disk_07, eval_disk_08`
- 回归用例：`eval_timeout_04`
