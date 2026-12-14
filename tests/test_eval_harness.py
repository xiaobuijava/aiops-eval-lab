"""阶段 2 单元测试：验证 56 条评测集、三层混合评分器、人工校准一致性、并发执行与报告对比。"""

from __future__ import annotations

import json
from pathlib import Path

from src.agent.v0_baseline import V0BaselineAgent
from src.eval.dataset import build_eval_cases, load_dataset_jsonl, save_dataset_jsonl
from src.eval.grader import (
    HeuristicEvidenceJudge,
    HybridGrader,
    LLMEvidenceJudge,
    compute_human_alignment,
)
from src.eval.reporter import render_comparison_markdown, render_single_run_markdown
from src.eval.runner import (
    EvalRunner,
    EvalRunReport,
    build_realistic_v0_mock_client,
    export_calibration_sample,
)
from src.llm_client import LLMResponse, ScriptedMockLLMClient, ToolCallRequest
from src.sandbox.environment import MicroserviceSandbox


def test_dataset_generation_and_roundtrip(tmp_path: Path) -> None:
    """验证 56 条评测集覆盖 7 类故障各 8 条，且 dev/test 拆分与 JSONL 存取完全一致。"""
    cases = build_eval_cases()
    assert len(cases) == 56

    dev_cases = [c for c in cases if c.split == "dev"]
    test_cases = [c for c in cases if c.split == "test"]
    assert len(dev_cases) == 14
    assert len(test_cases) == 42

    fault_counts: dict[str, int] = {}
    for c in cases:
        ft = c.scenario.fault_type
        fault_counts[ft] = fault_counts.get(ft, 0) + 1
    assert len(fault_counts) == 7
    assert all(cnt == 8 for cnt in fault_counts.values())

    jsonl_path = tmp_path / "eval_dataset.jsonl"
    save_dataset_jsonl(cases, jsonl_path)

    loaded_all = load_dataset_jsonl(jsonl_path)
    assert len(loaded_all) == 56

    loaded_hard = load_dataset_jsonl(jsonl_path, split="test", difficulty="hard")
    assert len(loaded_hard) > 0
    assert all(c.split == "test" and c.scenario.difficulty == "hard" for c in loaded_hard)


def test_hybrid_grader_and_error_taxonomy() -> None:
    """验证三层混合评分器对“误导+误伤”案例的精准打标，以及 LLM-as-a-Judge 响应解析。"""
    cascade_case = [c for c in build_eval_cases() if c.scenario.fault_type == "cascading_cache_failure"][0]
    sb = MicroserviceSandbox(cascade_case.scenario)

    # 模拟被表象误导：重复查 mysql-db + 查无关服务 + 误重启 mysql-db
    bad_client = ScriptedMockLLMClient(
        [
            LLMResponse(
                tool_calls=[
                    ToolCallRequest("c1", "query_metrics", json.dumps({"service": "mysql-db"})),
                    ToolCallRequest("c2", "query_metrics", json.dumps({"service": "mysql-db"})),
                    ToolCallRequest("c3", "query_metrics", json.dumps({"service": "inventory-service"})),
                ],
                total_tokens=300,
                latency_ms=10.0,
            ),
            LLMResponse(
                tool_calls=[ToolCallRequest("c4", "restart_service", json.dumps({"service": "mysql-db"}))],
                total_tokens=200,
                latency_ms=10.0,
            ),
            LLMResponse(
                content=json.dumps(
                    {
                        "root_cause_service": "mysql-db",
                        "fault_type": "traffic_spike",
                        "summary": "重启了 mysql-db",
                        "evidence": ["mysql-db CPU 高"],
                    },
                    ensure_ascii=False,
                ),
                total_tokens=200,
                latency_ms=10.0,
            ),
        ]
    )

    trace = V0BaselineAgent(bad_client).run(cascade_case.scenario, sb)
    grader = HybridGrader(evidence_judge=HeuristicEvidenceJudge())
    score = grader.grade(cascade_case, trace)

    assert score.overall_pass is False
    assert score.zero_collateral is False
    assert score.detected_loop is True
    assert score.redundant_read_ratio > 0.5
    assert "COLLATERAL_DAMAGE_WRITE" in score.error_tags
    assert "MISLED_BY_SYMPTOM_CASCADE" in score.error_tags
    assert "LOOP_DETECTED" in score.error_tags

    # 测试 LLM-as-a-Judge 协议解析
    judge_mock = ScriptedMockLLMClient(
        [LLMResponse(content='{"score": 4, "rationale": "引用了核心日志证据"}')]
    )
    llm_judge = LLMEvidenceJudge(judge_mock)
    j_score, j_reason = llm_judge.score(cascade_case, trace)
    assert j_score == 4
    assert "证据" in j_reason


def test_human_alignment_metrics() -> None:
    """验证人工一致性校准指标（含 Cohen's Kappa）计算正确。"""
    res_perfect = compute_human_alignment([5, 4, 2, 1, 5], [5, 4, 2, 1, 5])
    assert res_perfect["exact_agreement"] == 1.0
    assert res_perfect["cohens_kappa"] == 1.0

    res_partial = compute_human_alignment([5, 4, 3, 2, 4], [4, 4, 3, 2, 2])
    assert res_partial["within_one_agreement"] == 0.8
    assert 0.0 <= res_partial["binary_agreement"] <= 1.0


def test_runner_reporter_and_comparison(tmp_path: Path) -> None:
    """验证并发执行、报告渲染、人工校准表导出与双版本对比报告。"""
    cases = build_eval_cases()[:14]

    runner = EvalRunner(
        agent_factory=lambda c: V0BaselineAgent(build_realistic_v0_mock_client(c)),
        grader=HybridGrader(HeuristicEvidenceJudge()),
        max_workers=4,
    )
    report = runner.run(cases, agent_version="v0_baseline", model_name="mock-v0-sim", split="dev", is_mock_simulation=True)
    saved_json = report.save_json(tmp_path / "runs")
    reloaded = EvalRunReport.load_json(saved_json)
    assert reloaded.summary["total_cases"] == 14

    md = render_single_run_markdown(reloaded)
    assert "端到端通过率" in md
    assert "Error Taxonomy" in md

    calib_path = export_calibration_sample(reloaded, sample_size=6, output_dir=tmp_path / "calib")
    assert calib_path.exists()
    calib_items = json.loads(calib_path.read_text(encoding="utf-8"))
    assert len(calib_items) == 6

    cmp_md = render_comparison_markdown(reloaded, reloaded)
    assert "回归检测" in cmp_md


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        test_dataset_generation_and_roundtrip(tmp_dir)
        test_hybrid_grader_and_error_taxonomy()
        test_human_alignment_metrics()
        test_runner_reporter_and_comparison(tmp_dir)
    print("ALL 4 EVAL HARNESS TEST SUITES PASSED!")
