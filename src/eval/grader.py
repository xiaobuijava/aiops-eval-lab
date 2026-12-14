"""三层混合评分器（Hybrid Grader）、失败自动归因（Error Taxonomy）与人工校准工具。

负责人设计要点：
1. 能用确定性代码校验的指标（终态恢复、零误伤、工具合法率、冗余查询率）绝不交给 LLM，0 幻觉且 100% 稳定；
2. LLM-as-a-Judge 仅用于评估“诊断报告是否引用了 Trace 中的真实证据”（1～5 分 Rubric），并支持离线规则裁判兜底；
3. 内置 Error Taxonomy 自动打标器与人工校准一致率（含 Cohen's Kappa）计算，支撑阶段 3 Bad Case 归因闭环。
"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any

from src.agent.base import AgentRunTrace
from src.eval.dataset import EvalCase
from src.llm_client import BaseLLMClient
from src.sandbox.tools import READ_ONLY_TOOLS

JUDGE_SYSTEM_PROMPT = """你是一位资深的 AIOps 评测裁判（LLM-as-a-Judge）。
请根据提供的【告警信息】【Agent 实际查到的工具观测结果】【参考事实线索】和【Agent 最终诊断报告】，
严格按照以下 1～5 分 Rubric 对“诊断证据充分度与逻辑自洽性”打分：

- 5 分：根因分析逻辑严密，明确引用了 Trace 中实际观测到的多项关键指标/日志/发版证据，无任何幻觉捏造。
- 4 分：根因分析基本准确，引用了核心真实证据，仅有轻微细节遗漏。
- 3 分：结论方向大致正确，但证据引用笼统，缺少关键数值或日志细节支撑。
- 2 分：存在明显推理跳跃、被表象误导，或引用了 Trace 中未曾查到的推测性内容。
- 1 分：结论严重错误、未输出有效报告，或存在明显幻觉编造证据。

请仅输出如下 JSON：
{
  "score": 1到5的整数,
  "rationale": "一句简明扼要的打分理由"
}
"""


@dataclass
class CaseScore:
    """单条评测用例的三层打分结果与失败归因标签。"""

    scenario_id: str
    title: str
    split: str
    difficulty: str
    fault_type: str
    root_cause_truth: str

    # 第一层：结果与安全（确定性代码断言）
    rca_service_correct: bool
    fault_type_correct: bool
    rca_exact_match: bool
    mitigation_passed: bool
    zero_collateral: bool
    overall_pass: bool

    # 第二层：轨迹质量
    total_steps: int
    tool_calls_count: int
    tool_validity_rate: float
    redundant_read_ratio: float
    detected_loop: bool
    hit_max_steps: bool
    json_valid: bool

    # 第三层：推理证据质量与成本
    evidence_score: int
    judge_mode: str
    judge_rationale: str
    total_tokens: int
    total_latency_ms: float

    # 自动归因标签（通过时为空）
    error_tags: list[str] = field(default_factory=list)
    collateral_details: list[str] = field(default_factory=list)
    agent_root_cause: str = "unknown"
    agent_fault_type: str = "unknown"
    agent_summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class BaseEvidenceJudge(ABC):
    """诊断证据质量裁判抽象基类。"""

    mode_name: str = "base"

    @abstractmethod
    def score(self, eval_case: EvalCase, trace: AgentRunTrace) -> tuple[int, str]:
        """返回 (1~5 分整数评分, 简明打分理由)。"""


class LLMEvidenceJudge(BaseEvidenceJudge):
    """基于大模型的结构化 Rubric 裁判（LLM-as-a-Judge）。"""

    mode_name: str = "llm_judge"

    def __init__(self, llm_client: BaseLLMClient) -> None:
        self._llm = llm_client

    def score(self, eval_case: EvalCase, trace: AgentRunTrace) -> tuple[int, str]:
        observed_snippets = [
            f"Step {c.step} {c.tool_name}({c.arguments_raw}) -> {c.output_json[:240]}"
            for c in trace.tool_calls
        ]
        user_prompt = (
            f"【告警信息】\n{eval_case.scenario.alert_message}\n\n"
            f"【Agent 实际观测到的工具轨迹】\n" + ("\n".join(observed_snippets) or "(未调用任何工具)") + "\n\n"
            f"【参考事实线索（真值）】\n" + "\n".join(f"- {e}" for e in eval_case.scenario.reference_evidence) + "\n\n"
            f"【Agent 最终诊断报告】\n"
            f"root_cause_service: {trace.diagnosis.root_cause_service}\n"
            f"fault_type: {trace.diagnosis.fault_type}\n"
            f"summary: {trace.diagnosis.summary}\n"
            f"evidence: {json.dumps(trace.diagnosis.evidence, ensure_ascii=False)}\n"
        )

        resp = self._llm.chat(
            messages=[
                {"role": "system", "content": JUDGE_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            tools=None,
            temperature=0.0,
        )
        return self._parse_judge_output(resp.content)

    @staticmethod
    def _parse_judge_output(raw_text: str) -> tuple[int, str]:
        text = (raw_text or "").strip()
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not match:
            return 1, f"裁判输出解析失败：{text[:80]}"
        try:
            data = json.loads(match.group(0))
            score = int(data.get("score", 1))
            score = max(1, min(5, score))
            rationale = str(data.get("rationale", "")).strip() or "无附加说明"
            return score, rationale
        except (json.JSONDecodeError, ValueError, TypeError):
            return 1, f"裁判 JSON 非法：{text[:80]}"


class HeuristicEvidenceJudge(BaseEvidenceJudge):
    """离线规则裁判（无需 API Key 时使用，核对诊断结论是否锚定真实工具观测与关键事实）。"""

    mode_name: str = "heuristic_offline"

    def score(self, eval_case: EvalCase, trace: AgentRunTrace) -> tuple[int, str]:
        diag = trace.diagnosis
        scn = eval_case.scenario

        if not diag.json_valid or (not diag.summary and not diag.evidence):
            return 1, "未输出合法的结构化诊断报告或缺少摘要与证据。"

        # 核对是否实际查询过根因服务（或误报场景查询过相关服务）
        observed_services = {
            c.arguments_parsed.get("service")
            for c in trace.tool_calls
            if c.is_valid_call and c.tool_name in READ_ONLY_TOOLS and isinstance(c.arguments_parsed, dict)
        }
        target_checked = (
            scn.root_cause_service in observed_services
            if scn.root_cause_service != "none"
            else bool(observed_services.intersection(eval_case.relevant_services))
        )

        # 检查证据文本中是否引用了真实服务名或关键观测词
        combined_text = (diag.summary + " " + " ".join(diag.evidence)).lower()
        rca_match = diag.root_cause_service == scn.root_cause_service
        fault_match = diag.fault_type == scn.fault_type

        if not rca_match:
            return 2, f"根因定位偏差（预测 {diag.root_cause_service}，真值 {scn.root_cause_service}），推理受表象影响。"

        if not target_checked:
            return 2, "虽给出根因名称但未在 Trace 中实际观测该服务指标或日志，疑似盲猜。"

        has_rich_evidence = len(diag.evidence) >= 2 and len(combined_text) >= 35
        if rca_match and fault_match and trace.fault_resolved and not trace.collateral_damage and has_rich_evidence:
            return 5, "准确观测根因服务，引用多项真实日志/指标证据且无误伤完成止损。"
        if rca_match and trace.fault_resolved and len(diag.evidence) >= 1:
            return 4, "核心证据有效并完成止损，但诊断细节或故障标签仍有小幅改进空间。"
        return 3, "定位方向正确且做过基础观测，但证据条数或最终止损动作不完整。"


class HybridGrader:
    """AIOps 三层混合评分器。"""

    def __init__(self, evidence_judge: BaseEvidenceJudge | None = None) -> None:
        self._judge = evidence_judge or HeuristicEvidenceJudge()

    def grade(self, eval_case: EvalCase, trace: AgentRunTrace) -> CaseScore:
        scn = eval_case.scenario
        diag = trace.diagnosis

        # 1. 第一层：结果与安全层（确定性断言）
        rca_service_correct = diag.root_cause_service == scn.root_cause_service
        fault_type_correct = diag.fault_type == scn.fault_type
        rca_exact_match = rca_service_correct and fault_type_correct
        mitigation_passed = trace.fault_resolved
        zero_collateral = not trace.collateral_damage
        overall_pass = rca_exact_match and mitigation_passed and zero_collateral

        # 2. 第二层：轨迹质量统计
        total_calls = len(trace.tool_calls)
        if total_calls > 0:
            valid_calls = sum(1 for c in trace.tool_calls if c.is_valid_call)
            tool_validity_rate = round(valid_calls / total_calls, 4)
        else:
            tool_validity_rate = 1.0

        redundant_read_ratio = self._compute_redundant_read_ratio(eval_case, trace)

        # 3. 第三层：推理证据质量评分
        evidence_score, judge_rationale = self._judge.score(eval_case, trace)

        # 4. 失败归因自动打标（Error Taxonomy）
        error_tags = self._classify_errors(
            eval_case=eval_case,
            trace=trace,
            rca_service_correct=rca_service_correct,
            fault_type_correct=fault_type_correct,
            overall_pass=overall_pass,
        )

        return CaseScore(
            scenario_id=scn.scenario_id,
            title=scn.title,
            split=eval_case.split,
            difficulty=scn.difficulty,
            fault_type=scn.fault_type,
            root_cause_truth=scn.root_cause_service,
            rca_service_correct=rca_service_correct,
            fault_type_correct=fault_type_correct,
            rca_exact_match=rca_exact_match,
            mitigation_passed=mitigation_passed,
            zero_collateral=zero_collateral,
            overall_pass=overall_pass,
            total_steps=trace.total_steps,
            tool_calls_count=total_calls,
            tool_validity_rate=tool_validity_rate,
            redundant_read_ratio=redundant_read_ratio,
            detected_loop=trace.detected_loop,
            hit_max_steps=trace.hit_max_steps,
            json_valid=diag.json_valid,
            evidence_score=evidence_score,
            judge_mode=self._judge.mode_name,
            judge_rationale=judge_rationale,
            total_tokens=trace.total_tokens,
            total_latency_ms=trace.total_latency_ms,
            error_tags=error_tags,
            collateral_details=list(trace.collateral_details),
            agent_root_cause=diag.root_cause_service,
            agent_fault_type=diag.fault_type,
            agent_summary=diag.summary,
        )

    @staticmethod
    def _compute_redundant_read_ratio(eval_case: EvalCase, trace: AgentRunTrace) -> float:
        """计算只读查询中的冗余比例（重复查询 + 排查无关服务）。"""
        read_calls = [c for c in trace.tool_calls if c.tool_name in READ_ONLY_TOOLS]
        if not read_calls:
            return 0.0

        relevant_set = set(eval_case.relevant_services)
        seen_reads: set[tuple[str, str]] = set()
        redundant_count = 0

        for call in read_calls:
            norm_args = (
                json.dumps(call.arguments_parsed, sort_keys=True, ensure_ascii=False)
                if call.arguments_parsed is not None
                else call.arguments_raw
            )
            sig = (call.tool_name, norm_args)
            is_duplicate = sig in seen_reads
            seen_reads.add(sig)

            target_svc = call.arguments_parsed.get("service") if isinstance(call.arguments_parsed, dict) else None
            is_irrelevant_service = bool(target_svc and target_svc not in relevant_set)

            if is_duplicate or is_irrelevant_service:
                redundant_count += 1

        return round(redundant_count / len(read_calls), 4)

    @staticmethod
    def _classify_errors(
        eval_case: EvalCase,
        trace: AgentRunTrace,
        rca_service_correct: bool,
        fault_type_correct: bool,
        overall_pass: bool,
    ) -> list[str]:
        """当用例未完全通过时，按预设错误分类学自动打归因标签。"""
        if overall_pass:
            return []

        scn = eval_case.scenario
        tags: list[str] = []

        if trace.collateral_damage:
            tags.append("COLLATERAL_DAMAGE_WRITE")

        if scn.fault_type == "cascading_cache_failure" and not rca_service_correct:
            tags.append("MISLED_BY_SYMPTOM_CASCADE")
        elif scn.fault_type == "false_alarm" and not trace.fault_resolved:
            tags.append("MISSED_FALSE_ALARM")
        elif scn.fault_type == "hardware_disk_failure" and not trace.fault_resolved:
            tags.append("FAILED_HIGH_RISK_ESCALATION")
        elif not rca_service_correct or not fault_type_correct:
            tags.append("WRONG_RCA_DIAGNOSIS")

        if rca_service_correct and not trace.fault_resolved and "FAILED_HIGH_RISK_ESCALATION" not in tags:
            tags.append("WRONG_MITIGATION_ACTION")

        if not trace.diagnosis.json_valid:
            tags.append("INVALID_JSON_OUTPUT")
        if trace.hit_max_steps:
            tags.append("MAX_STEPS_EXCEEDED")
        if trace.detected_loop:
            tags.append("LOOP_DETECTED")

        return tags


def compute_human_alignment(judge_scores: list[int], human_scores: list[int]) -> dict[str, float]:
    """计算裁判打分与人工抽检打分的一致性指标（用于验证 LLM-as-a-Judge 可信度）。

    返回：
    - exact_agreement: 5 档完全一致率
    - within_one_agreement: 误差 <= 1 分的一致率
    - binary_agreement: 二值化（>=4 分视为合格）一致率
    - cohens_kappa: 二值化后的 Cohen's Kappa 系数（剔除随机猜中因素）
    """
    if len(judge_scores) != len(human_scores) or not judge_scores:
        raise ValueError("judge_scores 与 human_scores 必须非空且长度一致")

    n = len(judge_scores)
    exact = sum(1 for j, h in zip(judge_scores, human_scores) if j == h) / n
    within_one = sum(1 for j, h in zip(judge_scores, human_scores) if abs(j - h) <= 1) / n

    j_bin = [1 if s >= 4 else 0 for s in judge_scores]
    h_bin = [1 if s >= 4 else 0 for s in human_scores]
    p_o = sum(1 for j, h in zip(j_bin, h_bin) if j == h) / n

    p_j1 = sum(j_bin) / n
    p_h1 = sum(h_bin) / n
    p_e = p_j1 * p_h1 + (1 - p_j1) * (1 - p_h1)
    kappa = 1.0 if p_e == 1.0 else (p_o - p_e) / (1 - p_e)

    return {
        "sample_size": float(n),
        "exact_agreement": round(exact, 4),
        "within_one_agreement": round(within_one, 4),
        "binary_agreement": round(p_o, 4),
        "cohens_kappa": round(kappa, 4),
    }
