# AIOps Agent 多版本演进评测报告（`v0_baseline → v1_structured → v2_guarded`）


- **评测集拆分**：`dev`（共 `14` 条）
- **裁判模式**：`llm_judge`

## 一、版本演进核心指标对比

| 核心指标 | `v0_baseline` | `v1_structured` | `v2_guarded` | 总变化（v0_baseline → v2_guarded） |
| :--- | :---: | :---: | :---: | :---: |
| **端到端通过率（Overall Pass@1）** | 64.3% | 92.9% | 92.9% | 📈 +28.6pp |
| 根因精准匹配率（RCA Exact） | 100.0% | 100.0% | 100.0% | 0.0pp |
| 沙箱终态恢复率（Mitigation） | 100.0% | 92.9% | 92.9% | 📉 -7.1pp |
| **零误伤率（Zero-Collateral）** | 64.3% | 92.9% | 92.9% | 📈 +28.6pp |
| 冗余只读查询率（越低越好） | 34.9% | 36.5% | 30.1% | 📈 -4.9pp |
| 诊断证据充分度（1～5） | 5.0 | 5.0 | 5.0 | 📉 +0.0 |
| 单任务平均 Token（越低越好） | 18668.6 | 16113.7 | 15204.6 | 📈 -3464.0 |

## 二、各故障类型端到端通过率演进

| 故障类型 | `v0_baseline` | `v1_structured` | `v2_guarded` | 净变化 |
| :--- | :---: | :---: | :---: | :---: |
| `bad_deployment` | 100.0% | 100.0% | 100.0% | 0.0pp |
| `cascading_cache_failure` | 0.0% | 100.0% | 100.0% | 📈 +100.0pp |
| `downstream_timeout` | 100.0% | 50.0% | 50.0% | 📉 -50.0pp |
| `false_alarm` | 100.0% | 100.0% | 100.0% | 0.0pp |
| `hardware_disk_failure` | 50.0% | 100.0% | 100.0% | 📈 +50.0pp |
| `memory_leak` | 0.0% | 100.0% | 100.0% | 📈 +100.0pp |
| `traffic_spike` | 100.0% | 100.0% | 100.0% | 0.0pp |

## 三、全量回归验收（Regression Check）

- ✅ **净修复用例（v0_baseline Fail → v2_guarded Pass）**：`5` 条
- ⚠️ **回归退步用例（v0_baseline Pass → v2_guarded Fail）**：`1` 条

- 修复用例：`eval_cascade_01, eval_cascade_02, eval_leak_01, eval_leak_02, eval_disk_01`
- 回归用例：`eval_timeout_01`
