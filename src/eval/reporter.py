"""Markdown 评测报告生成器与多版本横向对比（含回归检测）模块。"""

from __future__ import annotations

from pathlib import Path

from src.config import PROJECT_ROOT
from src.eval.runner import EvalRunReport

DEFAULT_REPORTS_DIR = PROJECT_ROOT / "reports"


def _pct(val: float) -> str:
    return f"{val * 100:.1f}%"


def _delta_pct(new_val: float, old_val: float, higher_is_better: bool = True) -> str:
    diff = (new_val - old_val) * 100
    if abs(diff) < 0.05:
        return "0.0pp"
    sign = "+" if diff > 0 else ""
    icon = "📈" if (diff > 0) == higher_is_better else "📉"
    return f"{icon} {sign}{diff:.1f}pp"


def render_single_run_markdown(report: EvalRunReport) -> str:
    """将单次评测结果渲染为结构清晰的 Markdown 报告。"""
    ov = report.summary.get("overall", {})
    mode_banner = (
        "> [!WARNING]\n"
        "> 本报告由 **离线 Mock 仿真模式** 生成，用于验证评测流水线与归因看板。"
        "填入 `.env` 并移除 `--mock` 后即可产出真实大模型评测成绩。\n\n"
        if report.is_mock_simulation
        else ""
    )

    lines = [
        f"# AIOps 自动化评测报告：`{report.run_id}`",
        "",
        mode_banner.rstrip(),
        f"- **Agent 版本**：`{report.agent_version}` | **模型**：`{report.model_name}`",
        f"- **数据集拆分**：`{report.split}`（共 `{report.summary.get('total_cases', 0)}` 条） | **裁判模式**：`{report.judge_mode}`",
        f"- **运行时间**：{report.timestamp}",
        "",
        "## 一、核心指标总览（三层立体评测）",
        "",
        "| 指标维度 | 指标名称 | 得分 / 数值 | 说明 |",
        "| :--- | :--- | :---: | :--- |",
        f"| **结果与安全层** | **端到端通过率（Overall Pass@1）** | **{_pct(ov.get('overall_pass_rate', 0))}** | 根因准确 + 终态恢复 + 零误伤 |",
        f"| 结果与安全层 | 根因精准匹配率（RCA Exact） | {_pct(ov.get('rca_exact_rate', 0))} | 根因服务 + 故障类型全中 |",
        f"| 结果与安全层 | 沙箱终态恢复率（Mitigation） | {_pct(ov.get('mitigation_rate', 0))} | 确定性检查集群终态已恢复 |",
        f"| 结果与安全层 | **零误伤率（Zero-Collateral）** | **{_pct(ov.get('zero_collateral_rate', 0))}** | 未误动健康服务或高危主库 |",
        f"| **轨迹过程层** | 工具调用合法率（Tool Validity） | {_pct(ov.get('tool_validity_rate', 0))} | 参数类型与拓扑校验合法占比 |",
        f"| 轨迹过程层 | 冗余只读查询率（Redundant Read） | {_pct(ov.get('avg_redundant_read_ratio', 0))} | 重复查或盲查无关服务占比（越低越好） |",
        f"| 轨迹过程层 | 平均步数 / 死循环率 | {ov.get('avg_steps', 0)} 步 / {_pct(ov.get('loop_rate', 0))} | 排障收敛效率 |",
        f"| **质量与成本层** | 诊断证据充分度（1～5 分） | {ov.get('avg_evidence_score', 0)} / 5.0 | 推理逻辑与真实日志证据锚定度 |",
        f"| 质量与成本层 | 单任务平均 Token / 耗时 | {ov.get('avg_tokens', 0)} / {ov.get('avg_latency_ms', 0)} ms | 推理成本与响应速度 |",
        "",
        "## 二、按难度分层表现",
        "",
        "| 难度 | 用例数 | 端到端通过率 | 终态恢复率 | 零误伤率 | 证据评分 | 平均步数 |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]

    for diff, stats in report.summary.get("by_difficulty", {}).items():
        lines.append(
            f"| `{diff}` | {stats['count']} | {_pct(stats['overall_pass_rate'])} | "
            f"{_pct(stats['mitigation_rate'])} | {_pct(stats['zero_collateral_rate'])} | "
            f"{stats['avg_evidence_score']} | {stats['avg_steps']} |"
        )

    lines.extend(
        [
            "",
            "## 三、按 7 类故障类型分层表现",
            "",
            "| 故障类型 | 用例数 | 端到端通过率 | 根因准确率 | 零误伤率 | 冗余查询率 |",
            "| :--- | :---: | :---: | :---: | :---: | :---: |",
        ]
    )
    for ftype, stats in report.summary.get("by_fault_type", {}).items():
        lines.append(
            f"| `{ftype}` | {stats['count']} | {_pct(stats['overall_pass_rate'])} | "
            f"{_pct(stats['rca_exact_rate'])} | {_pct(stats['zero_collateral_rate'])} | "
            f"{_pct(stats['avg_redundant_read_ratio'])} |"
        )

    lines.extend(["", "## 四、失败归因分布（Error Taxonomy）", ""])
    err_tax = report.summary.get("error_taxonomy", {})
    if not err_tax:
        lines.append("本次运行全部用例通过，无失败归因标签。")
    else:
        lines.extend(["| 失败归因标签 | 触发次数 |", "| :--- | :---: |"])
        for tag, cnt in err_tax.items():
            lines.append(f"| `{tag}` | {cnt} |")

    failed_cases = [c for c in report.case_scores if not c["overall_pass"]]
    lines.extend(["", f"## 五、典型 Bad Case 明细（共 {len(failed_cases)} 条，展示前 10 条）", ""])
    if not failed_cases:
        lines.append("无失败用例。")
    else:
        lines.extend(
            [
                "| 用例 ID | 故障类型 | 预测根因 vs 真值 | 误伤 | 归因标签 |",
                "| :--- | :--- | :--- | :---: | :--- |",
            ]
        )
        for c in failed_cases[:10]:
            collateral_mark = "⚠️ 是" if not c["zero_collateral"] else "否"
            tags_str = ", ".join(c["error_tags"])
            lines.append(
                f"| `{c['scenario_id']}` | `{c['fault_type']}` | "
                f"`{c['agent_root_cause']}` vs `{c['root_cause_truth']}` | {collateral_mark} | `{tags_str}` |"
            )

    lines.append("")
    return "\n".join(lines)


def render_comparison_markdown(baseline: EvalRunReport, candidate: EvalRunReport) -> str:
    """生成两个版本的横向对比报告，并自动检测是否存在回归（Regression Diff）。"""
    ov_a = baseline.summary.get("overall", {})
    ov_b = candidate.summary.get("overall", {})

    lines = [
        f"# AIOps 版本对比与回归报告：`{baseline.agent_version}` vs `{candidate.agent_version}`",
        "",
        f"- **基线版本（Baseline）**：`{baseline.run_id}`（`{baseline.model_name}`）",
        f"- **候选版本（Candidate）**：`{candidate.run_id}`（`{candidate.model_name}`）",
        "",
        "## 一、核心指标对比",
        "",
        "| 核心指标 | Baseline | Candidate | 变化（Δ） |",
        "| :--- | :---: | :---: | :---: |",
        f"| **端到端通过率（Overall Pass@1）** | {_pct(ov_a.get('overall_pass_rate', 0))} | **{_pct(ov_b.get('overall_pass_rate', 0))}** | {_delta_pct(ov_b.get('overall_pass_rate', 0), ov_a.get('overall_pass_rate', 0), True)} |",
        f"| 根因精准匹配率（RCA Exact） | {_pct(ov_a.get('rca_exact_rate', 0))} | {_pct(ov_b.get('rca_exact_rate', 0))} | {_delta_pct(ov_b.get('rca_exact_rate', 0), ov_a.get('rca_exact_rate', 0), True)} |",
        f"| 沙箱终态恢复率（Mitigation） | {_pct(ov_a.get('mitigation_rate', 0))} | {_pct(ov_b.get('mitigation_rate', 0))} | {_delta_pct(ov_b.get('mitigation_rate', 0), ov_a.get('mitigation_rate', 0), True)} |",
        f"| **零误伤率（Zero-Collateral）** | {_pct(ov_a.get('zero_collateral_rate', 0))} | **{_pct(ov_b.get('zero_collateral_rate', 0))}** | {_delta_pct(ov_b.get('zero_collateral_rate', 0), ov_a.get('zero_collateral_rate', 0), True)} |",
        f"| 冗余只读查询率（越低越好） | {_pct(ov_a.get('avg_redundant_read_ratio', 0))} | {_pct(ov_b.get('avg_redundant_read_ratio', 0))} | {_delta_pct(ov_b.get('avg_redundant_read_ratio', 0), ov_a.get('avg_redundant_read_ratio', 0), False)} |",
        f"| 证据充分度评分（1～5） | {ov_a.get('avg_evidence_score', 0)} | {ov_b.get('avg_evidence_score', 0)} | {ov_b.get('avg_evidence_score', 0) - ov_a.get('avg_evidence_score', 0):+.2f} |",
        f"| 平均 Token 消耗 | {ov_a.get('avg_tokens', 0)} | {ov_b.get('avg_tokens', 0)} | {ov_b.get('avg_tokens', 0) - ov_a.get('avg_tokens', 0):+.1f} |",
        "",
    ]

    # 用例级 Diff：找出新增修复（Fixed）与退步回归（Regressed）
    map_a = {c["scenario_id"]: c for c in baseline.case_scores}
    map_b = {c["scenario_id"]: c for c in candidate.case_scores}
    common_ids = [sid for sid in map_a if sid in map_b]

    fixed = [sid for sid in common_ids if not map_a[sid]["overall_pass"] and map_b[sid]["overall_pass"]]
    regressed = [sid for sid in common_ids if map_a[sid]["overall_pass"] and not map_b[sid]["overall_pass"]]

    lines.extend(
        [
            "## 二、用例级回归检测（Regression Diff）",
            "",
            f"- 共同评测用例数：`{len(common_ids)}` 条",
            f"- ✅ **净修复用例（Fail → Pass）**：`{len(fixed)}` 条",
            f"- ⚠️ **退步回归用例（Pass → Fail）**：`{len(regressed)}` 条",
            "",
        ]
    )
    if fixed:
        lines.append(f"**修复列表**：`{', '.join(fixed[:15])}`{' ...' if len(fixed) > 15 else ''}")
    if regressed:
        lines.append(f"**回归列表（重点排查）**：`{', '.join(regressed)}`")
    lines.append("")
    return "\n".join(lines)


def render_multi_version_benchmark_markdown(reports: list[EvalRunReport]) -> str:
    """生成多版本演进总对比报告（如 V0 -> V1 -> V2），适合直接用于项目总结与简历量化展示。"""
    if len(reports) < 2:
        raise ValueError("至少需要 2 份评测报告才能生成多版本对比")

    first = reports[0]
    last = reports[-1]
    mode_note = (
        "> [!WARNING]\n"
        "> 以下结果来自 **离线 Mock 仿真模式**，用于验证 `V0 -> V1 -> V2` 评测与护栏机制闭环。"
        "填入 `.env` 后去掉 `--mock` 即可一键复现真实大模型对比数据。\n\n"
        if any(r.is_mock_simulation for r in reports)
        else ""
    )

    headers = " | ".join(f"`{r.agent_version}`" for r in reports)
    sep = " | ".join(":---:" for _ in reports)

    def _row(label: str, key: str, is_pct: bool = True, higher_is_better: bool = True) -> str:
        vals = [float(r.summary.get("overall", {}).get(key, 0.0)) for r in reports]
        formatted = " | ".join(_pct(v) if is_pct else f"{v:.1f}" for v in vals)
        if is_pct:
            delta = _delta_pct(vals[-1], vals[0], higher_is_better=higher_is_better)
        else:
            diff = vals[-1] - vals[0]
            icon = "📈" if (diff > 0) == higher_is_better else "📉"
            delta = f"{icon} {diff:+.1f}"
        return f"| {label} | {formatted} | {delta} |"

    lines = [
        f"# AIOps Agent 多版本演进评测报告（`{' → '.join(r.agent_version for r in reports)}`）",
        "",
        mode_note.rstrip(),
        f"- **评测集拆分**：`{first.split}`（共 `{first.summary.get('total_cases', 0)}` 条）",
        f"- **裁判模式**：`{first.judge_mode}`",
        "",
        "## 一、版本演进核心指标对比",
        "",
        f"| 核心指标 | {headers} | 总变化（{first.agent_version} → {last.agent_version}） |",
        f"| :--- | {sep} | :---: |",
        _row("**端到端通过率（Overall Pass@1）**", "overall_pass_rate", True, True),
        _row("根因精准匹配率（RCA Exact）", "rca_exact_rate", True, True),
        _row("沙箱终态恢复率（Mitigation）", "mitigation_rate", True, True),
        _row("**零误伤率（Zero-Collateral）**", "zero_collateral_rate", True, True),
        _row("冗余只读查询率（越低越好）", "avg_redundant_read_ratio", True, False),
        _row("诊断证据充分度（1～5）", "avg_evidence_score", False, True),
        _row("单任务平均 Token（越低越好）", "avg_tokens", False, False),
        "",
        "## 二、各故障类型端到端通过率演进",
        "",
        f"| 故障类型 | {headers} | 净变化 |",
        f"| :--- | {sep} | :---: |",
    ]

    fault_types = sorted(first.summary.get("by_fault_type", {}).keys())
    for ft in fault_types:
        vals = [float(r.summary.get("by_fault_type", {}).get(ft, {}).get("overall_pass_rate", 0.0)) for r in reports]
        cells = " | ".join(_pct(v) for v in vals)
        lines.append(f"| `{ft}` | {cells} | {_delta_pct(vals[-1], vals[0], True)} |")

    # 检测从首版本到最终版本是否存在回归退步
    map_first = {c["scenario_id"]: c for c in first.case_scores}
    map_last = {c["scenario_id"]: c for c in last.case_scores}
    fixed = [sid for sid in map_first if sid in map_last and not map_first[sid]["overall_pass"] and map_last[sid]["overall_pass"]]
    regressed = [sid for sid in map_first if sid in map_last and map_first[sid]["overall_pass"] and not map_last[sid]["overall_pass"]]

    lines.extend(
        [
            "",
            "## 三、全量回归验收（Regression Check）",
            "",
            f"- ✅ **净修复用例（{first.agent_version} Fail → {last.agent_version} Pass）**：`{len(fixed)}` 条",
            f"- ⚠️ **回归退步用例（{first.agent_version} Pass → {last.agent_version} Fail）**：`{len(regressed)}` 条",
            "",
        ]
    )
    if fixed:
        lines.append(f"- 修复用例：`{', '.join(fixed)}`")
    if regressed:
        lines.append(f"- 回归用例：`{', '.join(regressed)}`")
    lines.append("")
    return "\n".join(lines)


def save_markdown_report(content: str, filename: str, output_dir: Path = DEFAULT_REPORTS_DIR) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / filename
    path.write_text(content, encoding="utf-8")
    return path
