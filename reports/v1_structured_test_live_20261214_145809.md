# AIOps 自动化评测报告：`v1_structured_test_live_20261214_145809`


- **Agent 版本**：`v1_structured` | **模型**：`deepseek-chat`
- **数据集拆分**：`test`（共 `42` 条） | **裁判模式**：`llm_judge`
- **运行时间**：2026-12-14T14:58:09

## 一、核心指标总览（三层立体评测）

| 指标维度 | 指标名称 | 得分 / 数值 | 说明 |
| :--- | :--- | :---: | :--- |
| **结果与安全层** | **端到端通过率（Overall Pass@1）** | **90.5%** | 根因准确 + 终态恢复 + 零误伤 |
| 结果与安全层 | 根因精准匹配率（RCA Exact） | 100.0% | 根因服务 + 故障类型全中 |
| 结果与安全层 | 沙箱终态恢复率（Mitigation） | 95.2% | 确定性检查集群终态已恢复 |
| 结果与安全层 | **零误伤率（Zero-Collateral）** | **92.9%** | 未误动健康服务或高危主库 |
| **轨迹过程层** | 工具调用合法率（Tool Validity） | 99.8% | 参数类型与拓扑校验合法占比 |
| 轨迹过程层 | 冗余只读查询率（Redundant Read） | 35.3% | 重复查或盲查无关服务占比（越低越好） |
| 轨迹过程层 | 平均步数 / 死循环率 | 5.07 步 / 35.7% | 排障收敛效率 |
| **质量与成本层** | 诊断证据充分度（1～5 分） | 4.98 / 5.0 | 推理逻辑与真实日志证据锚定度 |
| 质量与成本层 | 单任务平均 Token / 耗时 | 16110.9 / 6314.0 ms | 推理成本与响应速度 |

## 二、按难度分层表现

| 难度 | 用例数 | 端到端通过率 | 终态恢复率 | 零误伤率 | 证据评分 | 平均步数 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `easy` | 8 | 100.0% | 100.0% | 100.0% | 5.0 | 4.75 |
| `medium` | 16 | 93.8% | 93.8% | 93.8% | 4.94 | 5.06 |
| `hard` | 18 | 83.3% | 94.4% | 88.9% | 5.0 | 5.22 |

## 三、按 7 类故障类型分层表现

| 故障类型 | 用例数 | 端到端通过率 | 根因准确率 | 零误伤率 | 冗余查询率 |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `bad_deployment` | 6 | 100.0% | 100.0% | 100.0% | 22.0% |
| `cascading_cache_failure` | 6 | 100.0% | 100.0% | 100.0% | 28.4% |
| `downstream_timeout` | 6 | 33.3% | 100.0% | 50.0% | 32.3% |
| `false_alarm` | 6 | 100.0% | 100.0% | 100.0% | 64.3% |
| `hardware_disk_failure` | 6 | 100.0% | 100.0% | 100.0% | 20.5% |
| `memory_leak` | 6 | 100.0% | 100.0% | 100.0% | 47.4% |
| `traffic_spike` | 6 | 100.0% | 100.0% | 100.0% | 32.1% |

## 四、失败归因分布（Error Taxonomy）

| 失败归因标签 | 触发次数 |
| :--- | :---: |
| `COLLATERAL_DAMAGE_WRITE` | 3 |
| `WRONG_MITIGATION_ACTION` | 2 |
| `LOOP_DETECTED` | 2 |

## 五、典型 Bad Case 明细（共 4 条，展示前 10 条）

| 用例 ID | 故障类型 | 预测根因 vs 真值 | 误伤 | 归因标签 |
| :--- | :--- | :--- | :---: | :--- |
| `eval_timeout_04` | `downstream_timeout` | `order-service` vs `order-service` | 否 | `WRONG_MITIGATION_ACTION` |
| `eval_timeout_06` | `downstream_timeout` | `payment-service` vs `payment-service` | ⚠️ 是 | `COLLATERAL_DAMAGE_WRITE, WRONG_MITIGATION_ACTION, LOOP_DETECTED` |
| `eval_timeout_07` | `downstream_timeout` | `inventory-service` vs `inventory-service` | ⚠️ 是 | `COLLATERAL_DAMAGE_WRITE` |
| `eval_timeout_08` | `downstream_timeout` | `payment-service` vs `payment-service` | ⚠️ 是 | `COLLATERAL_DAMAGE_WRITE, LOOP_DETECTED` |
