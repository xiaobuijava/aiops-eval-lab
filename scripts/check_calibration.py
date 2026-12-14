"""人工抽检与 LLM-as-a-Judge 一致性校准计算命令行工具。

使用方式：
    # 1. 打开 reports/calibration/<run_id>_calibration.json，为抽检样本填入 human_score（1~5）后运行：
    python3 scripts/check_calibration.py --file reports/calibration/xxx_calibration.json

    # 2. 离线演示模式（自动模拟一组带轻微偏差的人工评分以查看输出指标格式）：
    python3 scripts/check_calibration.py --file reports/calibration/xxx_calibration.json --demo-fill
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.eval.grader import compute_human_alignment


def main() -> None:
    parser = argparse.ArgumentParser(description="计算裁判模型与人工抽检评分的一致性（含 Cohen's Kappa）")
    parser.add_argument("--file", type=str, required=True, help="校准抽检 JSON 文件路径")
    parser.add_argument("--demo-fill", action="store_true", help="演示模式：为未填项自动生成模拟人工评分")
    args = parser.parse_args()

    path = Path(args.file)
    if not path.exists():
        print(f"错误：未找到文件 {path}")
        sys.exit(1)

    items = json.loads(path.read_text(encoding="utf-8"))
    judge_scores: list[int] = []
    human_scores: list[int] = []
    disagreements: list[tuple[str, int, int, str]] = []

    for idx, item in enumerate(items):
        j_score = int(item["judge_score"])
        h_raw = item.get("human_score")
        if h_raw is None:
            if not args.demo_fill:
                continue
            # 演示模式：模拟 85% 一致，少数样本存在 ±1 分偏差
            h_score = max(1, min(5, j_score - 1 if idx % 6 == 0 else j_score))
        else:
            h_score = int(h_raw)

        judge_scores.append(j_score)
        human_scores.append(h_score)
        if abs(j_score - h_score) >= 1:
            disagreements.append((item["scenario_id"], j_score, h_score, item.get("title", "")))

    if not human_scores:
        print("尚未检测到任何已填写的 human_score。请先在 JSON 文件中填入 1～5 的整数评分，或加 --demo-fill 查看示例。")
        sys.exit(1)

    metrics = compute_human_alignment(judge_scores, human_scores)
    print("=" * 64)
    print(f"裁判一致性校准报告（样本数：{int(metrics['sample_size'])} 条）")
    if args.demo_fill:
        print("[提示] 当前使用了 --demo-fill 模拟人工评分，正式实验请填写真实人工抽检分数。")
    print("=" * 64)
    print(f"完全一致率 (Exact Agreement)     : {metrics['exact_agreement'] * 100:.1f}%")
    print(f"±1 分内一致率 (Within-1 Agree)   : {metrics['within_one_agreement'] * 100:.1f}%")
    print(f"二值合格一致率 (>=4 分 Binary)   : {metrics['binary_agreement'] * 100:.1f}%")
    print(f"Cohen's Kappa 系数               : {metrics['cohens_kappa']:.4f}")

    if disagreements:
        print("\n--- 存在分歧的抽检样本（建议复核 Rubric 描述） ---")
        for sid, js, hs, title in disagreements:
            print(f"- {sid}: Judge={js}, Human={hs} | {title}")


if __name__ == "__main__":
    main()
