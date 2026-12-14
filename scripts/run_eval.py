"""自动化评测与多版本对比命令行入口（Eval Harness CLI）。

常用命令示例：
    # 1. 重新生成 56 条标准 JSONL 评测集
    python3 scripts/run_eval.py --build-dataset

    # 2. 单版本离线评测（支持 v0 / v1 / v2）
    python3 scripts/run_eval.py --agent v2 --split test --mock

    # 3. 一键跑完 V0 -> V1 -> V2 三版本控制变量对比实验（推荐！）
    python3 scripts/run_eval.py --benchmark-all --split test --mock

    # 4. 填好 .env 后去掉 --mock，连接真实大模型跑三版本正式对比
    python3 scripts/run_eval.py --benchmark-all --split test --workers 4

    # 5. 对比任意两次历史评测 JSON 并输出回归检测报告
    python3 scripts/run_eval.py --compare reports/runs/run_a.json reports/runs/run_b.json
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Callable

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.agent.base import BaseAIOpsAgent
from src.agent.v0_baseline import V0BaselineAgent
from src.agent.v1_structured import V1StructuredAgent
from src.agent.v2_guarded import V2GuardedAgent
from src.config import AppConfig, load_config
from src.eval.dataset import (
    DEFAULT_DATASET_PATH,
    EvalCase,
    build_eval_cases,
    load_dataset_jsonl,
    save_dataset_jsonl,
)
from src.eval.grader import HeuristicEvidenceJudge, HybridGrader, LLMEvidenceJudge
from src.eval.reporter import (
    render_comparison_markdown,
    render_multi_version_benchmark_markdown,
    render_single_run_markdown,
    save_markdown_report,
)
from src.eval.runner import (
    EvalRunner,
    EvalRunReport,
    GuardrailAwareMockClient,
    build_realistic_v0_mock_client,
    export_calibration_sample,
)
from src.llm_client import OpenAICompatibleClient

AGENT_REGISTRY: dict[str, tuple[str, type[BaseAIOpsAgent]]] = {
    "v0": ("v0_baseline", V0BaselineAgent),
    "v1": ("v1_structured", V1StructuredAgent),
    "v2": ("v2_guarded", V2GuardedAgent),
}


def _build_agent_factory(
    agent_key: str,
    config: AppConfig,
    use_mock: bool,
) -> tuple[str, str, Callable[[EvalCase], BaseAIOpsAgent], HybridGrader]:
    version_name, agent_cls = AGENT_REGISTRY[agent_key]

    if use_mock:
        if agent_key == "v0":
            def factory(case: EvalCase) -> BaseAIOpsAgent:
                return agent_cls(llm_client=build_realistic_v0_mock_client(case), max_steps=12)

            model_name = "mock-v0-sim"
        else:
            def factory(case: EvalCase) -> BaseAIOpsAgent:
                return agent_cls(llm_client=GuardrailAwareMockClient(case, model_name=f"mock-{agent_key}-sim"), max_steps=12)

            model_name = f"mock-{agent_key}-sim"
        grader = HybridGrader(evidence_judge=HeuristicEvidenceJudge())
        return version_name, model_name, factory, grader

    live_agent_client = OpenAICompatibleClient(config.agent_llm)
    live_judge_client = OpenAICompatibleClient(config.judge_llm)

    def live_factory(case: EvalCase) -> BaseAIOpsAgent:
        return agent_cls(llm_client=live_agent_client, max_steps=12)

    grader = HybridGrader(evidence_judge=LLMEvidenceJudge(live_judge_client))
    return version_name, config.agent_llm.model, live_factory, grader


def _run_single_agent(
    agent_key: str,
    cases: list[EvalCase],
    config: AppConfig,
    split_name: str,
    workers: int,
    use_mock: bool,
    save_traces: bool,
) -> tuple[EvalRunReport, Path, Path]:
    version_name, model_name, factory, grader = _build_agent_factory(agent_key, config, use_mock)
    runner = EvalRunner(
        agent_factory=factory,
        grader=grader,
        max_workers=workers,
        save_traces_dir=config.trace_dir if save_traces else None,
    )
    print(f"\n>>> 开始运行评测：agent={version_name}, split={split_name}, 用例数={len(cases)}, mock={use_mock} ...")
    report = runner.run(
        cases=cases,
        agent_version=version_name,
        model_name=model_name,
        split=split_name,
        is_mock_simulation=use_mock,
    )
    json_path = report.save_json()
    md_path = save_markdown_report(render_single_run_markdown(report), f"{report.run_id}.md")
    export_calibration_sample(report, sample_size=min(15, len(cases)))

    ov = report.summary["overall"]
    print(
        f"    Pass@1={ov['overall_pass_rate']*100:.1f}% | "
        f"RCA={ov['rca_exact_rate']*100:.1f}% | "
        f"Zero-Collateral={ov['zero_collateral_rate']*100:.1f}% | "
        f"RedundantRead={ov['avg_redundant_read_ratio']*100:.1f}% | "
        f"Tokens={ov['avg_tokens']}"
    )
    return report, json_path, md_path


def main() -> None:
    parser = argparse.ArgumentParser(description="AIOps 自动化评测与多版本对比工具")
    parser.add_argument("--build-dataset", action="store_true", help="重新生成 56 条标准 JSONL 评测集")
    parser.add_argument("--agent", type=str, default="v0", choices=["v0", "v1", "v2"], help="选择单个被测 Agent 版本")
    parser.add_argument("--benchmark-all", action="store_true", help="一键顺序运行 v0 / v1 / v2 并生成演进对比报告")
    parser.add_argument("--split", type=str, default="all", choices=["all", "dev", "test"], help="评测集拆分")
    parser.add_argument("--difficulty", type=str, default=None, choices=["easy", "medium", "hard"], help="按难度过滤")
    parser.add_argument("--limit", type=int, default=None, help="限制运行前 N 条用例")
    parser.add_argument("--workers", type=int, default=4, help="并发执行线程数（默认 4）")
    parser.add_argument("--mock", action="store_true", help="离线 Mock 仿真模式（无需配置 API Key）")
    parser.add_argument("--save-traces", action="store_true", help="将每条用例的 Trace 保存到 reports/traces")
    parser.add_argument("--compare", nargs=2, metavar=("BASELINE_JSON", "CANDIDATE_JSON"), help="对比两次评测 JSON")
    args = parser.parse_args()

    if args.build_dataset:
        cases = build_eval_cases()
        out = save_dataset_jsonl(cases, DEFAULT_DATASET_PATH)
        dev_cnt = sum(1 for c in cases if c.split == "dev")
        test_cnt = sum(1 for c in cases if c.split == "test")
        print(f"已生成标准评测集：{out}（总计 {len(cases)} 条：dev={dev_cnt}, test={test_cnt}）")
        return

    if args.compare:
        base_report = EvalRunReport.load_json(Path(args.compare[0]))
        cand_report = EvalRunReport.load_json(Path(args.compare[1]))
        md = render_comparison_markdown(base_report, cand_report)
        out_md = save_markdown_report(md, f"compare_{base_report.agent_version}_vs_{cand_report.agent_version}.md")
        print(md)
        print(f"\n对比报告已保存至：{out_md}")
        return

    split_filter = None if args.split == "all" else args.split
    cases = load_dataset_jsonl(
        dataset_path=DEFAULT_DATASET_PATH,
        split=split_filter,
        difficulty=args.difficulty,
    )
    if args.limit:
        cases = cases[: args.limit]
    if not cases:
        print("没有匹配到任何评测用例，请检查过滤条件。")
        sys.exit(1)

    config = load_config()

    if args.benchmark_all:
        reports: list[EvalRunReport] = []
        for key in ("v0", "v1", "v2"):
            rep, _, _ = _run_single_agent(
                agent_key=key,
                cases=cases,
                config=config,
                split_name=args.split,
                workers=args.workers,
                use_mock=args.mock,
                save_traces=args.save_traces,
            )
            reports.append(rep)

        mode_tag = "mock" if args.mock else "live"
        bench_md = render_multi_version_benchmark_markdown(reports)
        bench_path = save_markdown_report(bench_md, f"benchmark_v0_v1_v2_{args.split}_{mode_tag}.md")
        print("\n" + "=" * 72)
        print(f"三版本对比总报告已生成：{bench_path}")
        print("=" * 72)
        return

    report, json_path, md_path = _run_single_agent(
        agent_key=args.agent,
        cases=cases,
        config=config,
        split_name=args.split,
        workers=args.workers,
        use_mock=args.mock,
        save_traces=args.save_traces,
    )
    print(f"\n结果 JSON : {json_path}")
    print(f"评测报告  : {md_path}")


if __name__ == "__main__":
    main()
