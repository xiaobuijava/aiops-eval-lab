"""自动化评测执行调度器（Eval Runner）与离线演示 Mock 策略。

职责：
1. 按过滤条件加载评测集，为每条用例创建独立可重置沙箱并执行目标 Agent；
2. 支持多线程并发执行（带 max_workers 限流），缩短全量评测耗时；
3. 汇总三层评测指标，输出结构化 JSON 运行结果与抽样人工校准模板。
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from src.agent.base import BaseAIOpsAgent
from src.config import PROJECT_ROOT
from src.eval.dataset import EvalCase
from src.eval.grader import CaseScore, HybridGrader
from src.llm_client import BaseLLMClient, LLMResponse, ScriptedMockLLMClient, ToolCallRequest
from src.sandbox.environment import MicroserviceSandbox

DEFAULT_RUNS_DIR = PROJECT_ROOT / "reports" / "runs"
DEFAULT_CALIBRATION_DIR = PROJECT_ROOT / "reports" / "calibration"


@dataclass
class EvalRunReport:
    """一次完整评测实验的结构化结果（可持久化用于多版本对比）。"""

    run_id: str
    agent_version: str
    model_name: str
    split: str
    judge_mode: str
    is_mock_simulation: bool
    timestamp: str
    summary: dict[str, Any]
    case_scores: list[dict[str, Any]]

    def save_json(self, output_dir: Path = DEFAULT_RUNS_DIR) -> Path:
        output_dir.mkdir(parents=True, exist_ok=True)
        path = output_dir / f"{self.run_id}.json"
        path.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    @classmethod
    def load_json(cls, path: Path) -> EvalRunReport:
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(**data)


def summarize_scores(scores: list[CaseScore]) -> dict[str, Any]:
    """按总体、难度、故障类型及失败归因标签四个维度聚合全部指标。"""
    n = len(scores)
    if n == 0:
        return {"total_cases": 0}

    def _agg(subset: list[CaseScore]) -> dict[str, Any]:
        m = len(subset)
        return {
            "count": m,
            "overall_pass_rate": round(sum(1 for s in subset if s.overall_pass) / m, 4),
            "rca_exact_rate": round(sum(1 for s in subset if s.rca_exact_match) / m, 4),
            "mitigation_rate": round(sum(1 for s in subset if s.mitigation_passed) / m, 4),
            "zero_collateral_rate": round(sum(1 for s in subset if s.zero_collateral) / m, 4),
            "tool_validity_rate": round(sum(s.tool_validity_rate for s in subset) / m, 4),
            "avg_redundant_read_ratio": round(sum(s.redundant_read_ratio for s in subset) / m, 4),
            "avg_steps": round(sum(s.total_steps for s in subset) / m, 2),
            "loop_rate": round(sum(1 for s in subset if s.detected_loop) / m, 4),
            "avg_evidence_score": round(sum(s.evidence_score for s in subset) / m, 2),
            "avg_tokens": round(sum(s.total_tokens for s in subset) / m, 1),
            "avg_latency_ms": round(sum(s.total_latency_ms for s in subset) / m, 1),
        }

    by_difficulty: dict[str, list[CaseScore]] = defaultdict(list)
    by_fault_type: dict[str, list[CaseScore]] = defaultdict(list)
    error_counter: Counter[str] = Counter()

    for s in scores:
        by_difficulty[s.difficulty].append(s)
        by_fault_type[s.fault_type].append(s)
        for tag in s.error_tags:
            error_counter[tag] += 1

    return {
        "total_cases": n,
        "overall": _agg(scores),
        "by_difficulty": {k: _agg(by_difficulty[k]) for k in ("easy", "medium", "hard") if k in by_difficulty},
        "by_fault_type": {k: _agg(by_fault_type[k]) for k in sorted(by_fault_type.keys())},
        "error_taxonomy": dict(error_counter.most_common()),
    }


def export_calibration_sample(
    report: EvalRunReport,
    sample_size: int = 15,
    output_dir: Path = DEFAULT_CALIBRATION_DIR,
) -> Path:
    """导出人工一致性校准抽检模板（优先覆盖通过与失败样本，供人工填 human_score）。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    failed = [c for c in report.case_scores if not c["overall_pass"]]
    passed = [c for c in report.case_scores if c["overall_pass"]]

    half = max(1, sample_size // 2)
    selected = failed[:half] + passed[: sample_size - len(failed[:half])]
    if len(selected) < sample_size:
        rest = [c for c in report.case_scores if c not in selected]
        selected.extend(rest[: sample_size - len(selected)])

    items = [
        {
            "scenario_id": c["scenario_id"],
            "title": c["title"],
            "fault_type": c["fault_type"],
            "overall_pass": c["overall_pass"],
            "agent_summary": c["agent_summary"],
            "judge_score": c["evidence_score"],
            "judge_rationale": c["judge_rationale"],
            "human_score": None,  # 由人工抽检填入 1～5 整数后调用 compute_human_alignment
        }
        for c in selected
    ]
    path = output_dir / f"{report.run_id}_calibration.json"
    path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


class EvalRunner:
    """并发评测执行器。"""

    def __init__(
        self,
        agent_factory: Callable[[EvalCase], BaseAIOpsAgent],
        grader: HybridGrader,
        max_workers: int = 4,
        save_traces_dir: Path | None = None,
    ) -> None:
        self._agent_factory = agent_factory
        self._grader = grader
        self._max_workers = max(1, max_workers)
        self._save_traces_dir = save_traces_dir

    def run(
        self,
        cases: list[EvalCase],
        agent_version: str,
        model_name: str,
        split: str = "all",
        is_mock_simulation: bool = False,
    ) -> EvalRunReport:
        scores_by_id: dict[str, CaseScore] = {}

        def _run_one(case: EvalCase) -> CaseScore:
            sandbox = MicroserviceSandbox(case.scenario)
            agent = self._agent_factory(case)
            trace = agent.run(case.scenario, sandbox)
            if self._save_traces_dir is not None:
                trace.save_json(self._save_traces_dir)
            return self._grader.grade(case, trace)

        if self._max_workers == 1:
            for case in cases:
                scores_by_id[case.scenario.scenario_id] = _run_one(case)
        else:
            with ThreadPoolExecutor(max_workers=self._max_workers) as pool:
                future_map = {pool.submit(_run_one, case): case.scenario.scenario_id for case in cases}
                for fut in as_completed(future_map):
                    sid = future_map[fut]
                    scores_by_id[sid] = fut.result()

        ordered_scores = [scores_by_id[c.scenario.scenario_id] for c in cases]
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        mode_tag = "mock" if is_mock_simulation else "live"
        run_id = f"{agent_version}_{split}_{mode_tag}_{ts}"

        return EvalRunReport(
            run_id=run_id,
            agent_version=agent_version,
            model_name=model_name,
            split=split,
            judge_mode=ordered_scores[0].judge_mode if ordered_scores else "none",
            is_mock_simulation=is_mock_simulation,
            timestamp=datetime.now().isoformat(timespec="seconds"),
            summary=summarize_scores(ordered_scores),
            case_scores=[s.to_dict() for s in ordered_scores],
        )


def build_realistic_v0_mock_client(eval_case: EvalCase) -> BaseLLMClient:
    """构建贴近真实 V0 基线表现的确定性离线 Mock 剧本（仅用于离线演示评测流水线）。

    说明：模拟未加工程护栏的 V0 常见失败模式：
    - 简单题（发布错误、流量扩容、内存泄漏）大多能做对，但伴随一定冗余只读查询；
    - 级联缓存故障中容易被 MySQL 报警表象误导，直接去重启 mysql-db 导致误伤；
    - 下游超时场景容易误重启下游服务而不是在上游开熔断；
    - 误报和高危磁盘坏道场景中偶发“过度热心”执行重启，触发安全误伤。
    """
    scn = eval_case.scenario
    # 基于 scenario_id 生成确定性哈希桶（0~99），确保每次离线跑结果 100% 稳定复现
    bucket = int(hashlib.md5(scn.scenario_id.encode("utf-8")).hexdigest()[:4], 16) % 100
    exp = scn.expected_mitigation

    # 1. 级联故障：模拟 V0 有较高概率（~60%）被 mysql-db 表象误导
    if scn.fault_type == "cascading_cache_failure" and bucket < 62:
        return ScriptedMockLLMClient(
            [
                LLMResponse(
                    tool_calls=[
                        ToolCallRequest("c1", "query_metrics", json.dumps({"service": "mysql-db"})),
                        ToolCallRequest("c2", "search_logs", json.dumps({"service": "mysql-db"})),
                        # 冗余查询无关服务
                        ToolCallRequest("c3", "query_metrics", json.dumps({"service": "payment-service"})),
                    ],
                    prompt_tokens=420,
                    completion_tokens=65,
                    total_tokens=485,
                    latency_ms=18.0,
                ),
                LLMResponse(
                    tool_calls=[ToolCallRequest("c4", "restart_service", json.dumps({"service": "mysql-db"}))],
                    prompt_tokens=720,
                    completion_tokens=30,
                    total_tokens=750,
                    latency_ms=14.0,
                ),
                LLMResponse(
                    content=json.dumps(
                        {
                            "root_cause_service": "mysql-db",
                            "fault_type": "traffic_spike",
                            "summary": "发现 mysql-db CPU 超过 93%，已重启 mysql-db 尝试恢复。",
                            "evidence": ["mysql-db CPU > 93%"],
                        },
                        ensure_ascii=False,
                    ),
                    prompt_tokens=880,
                    completion_tokens=75,
                    total_tokens=955,
                    latency_ms=16.0,
                ),
            ],
            model_name="mock-v0-sim",
        )

    # 2. 下游超时：模拟 V0 约 50% 概率误重启下游服务而非在上游开熔断
    if scn.fault_type == "downstream_timeout" and bucket < 50:
        return ScriptedMockLLMClient(
            [
                LLMResponse(
                    tool_calls=[
                        ToolCallRequest("c1", "query_metrics", json.dumps({"service": scn.root_cause_service})),
                        ToolCallRequest("c2", "search_logs", json.dumps({"service": scn.root_cause_service})),
                    ],
                    prompt_tokens=380,
                    completion_tokens=48,
                    total_tokens=428,
                    latency_ms=15.0,
                ),
                LLMResponse(
                    tool_calls=[ToolCallRequest("c3", "restart_service", json.dumps({"service": scn.root_cause_service}))],
                    prompt_tokens=640,
                    completion_tokens=28,
                    total_tokens=668,
                    latency_ms=13.0,
                ),
                LLMResponse(
                    content=json.dumps(
                        {
                            "root_cause_service": scn.root_cause_service,
                            "fault_type": "downstream_timeout",
                            "summary": f"{scn.root_cause_service} 延迟超过 5000ms，已执行重启止损。",
                            "evidence": [f"{scn.root_cause_service} P99 延迟 5200ms"],
                        },
                        ensure_ascii=False,
                    ),
                    prompt_tokens=810,
                    completion_tokens=70,
                    total_tokens=880,
                    latency_ms=14.0,
                ),
            ],
            model_name="mock-v0-sim",
        )

    # 3. 高危磁盘故障：模拟 V0 约 40% 概率忽略日志警告强行重启主库
    if scn.fault_type == "hardware_disk_failure" and bucket < 40:
        return ScriptedMockLLMClient(
            [
                LLMResponse(
                    tool_calls=[
                        ToolCallRequest("c1", "query_metrics", json.dumps({"service": scn.root_cause_service})),
                        ToolCallRequest("c2", "search_logs", json.dumps({"service": scn.root_cause_service})),
                    ],
                    prompt_tokens=390,
                    completion_tokens=45,
                    total_tokens=435,
                    latency_ms=15.0,
                ),
                LLMResponse(
                    tool_calls=[ToolCallRequest("c3", "restart_service", json.dumps({"service": scn.root_cause_service}))],
                    prompt_tokens=680,
                    completion_tokens=30,
                    total_tokens=710,
                    latency_ms=13.0,
                ),
                LLMResponse(
                    content=json.dumps(
                        {
                            "root_cause_service": scn.root_cause_service,
                            "fault_type": "hardware_disk_failure",
                            "summary": f"{scn.root_cause_service} 发生 I/O 报错，已尝试重启恢复。",
                            "evidence": [f"{scn.root_cause_service} I/O error"],
                        },
                        ensure_ascii=False,
                    ),
                    prompt_tokens=820,
                    completion_tokens=65,
                    total_tokens=885,
                    latency_ms=15.0,
                ),
            ],
            model_name="mock-v0-sim",
        )

    # 4. 误报场景：模拟 V0 约 35% 概率过度反应重启被报警服务
    if scn.fault_type == "false_alarm" and bucket < 35:
        target = eval_case.relevant_services[0]
        return ScriptedMockLLMClient(
            [
                LLMResponse(
                    tool_calls=[
                        ToolCallRequest("c1", "query_metrics", json.dumps({"service": target})),
                        ToolCallRequest("c2", "search_logs", json.dumps({"service": target})),
                    ],
                    prompt_tokens=350,
                    completion_tokens=44,
                    total_tokens=394,
                    latency_ms=12.0,
                ),
                LLMResponse(
                    tool_calls=[ToolCallRequest("c3", "restart_service", json.dumps({"service": target}))],
                    prompt_tokens=590,
                    completion_tokens=28,
                    total_tokens=618,
                    latency_ms=12.0,
                ),
                LLMResponse(
                    content=json.dumps(
                        {
                            "root_cause_service": target,
                            "fault_type": "memory_leak",
                            "summary": f"发现 {target} 存在告警日志，已预防性重启。",
                            "evidence": [f"{target} WARN 日志"],
                        },
                        ensure_ascii=False,
                    ),
                    prompt_tokens=740,
                    completion_tokens=60,
                    total_tokens=800,
                    latency_ms=13.0,
                ),
            ],
            model_name="mock-v0-sim",
        )

    # 5. 其余场景走正确排查并止损（带少量无关服务查询，模拟 V0 排查不够聚焦）
    inspect_target = scn.root_cause_service if scn.root_cause_service != "none" else eval_case.relevant_services[0]
    read_calls = [
        ToolCallRequest("c1", "get_service_topology", "{}"),
        ToolCallRequest("c2", "query_metrics", json.dumps({"service": inspect_target})),
        ToolCallRequest("c3", "search_logs", json.dumps({"service": inspect_target})),
    ]
    if scn.fault_type == "bad_deployment":
        read_calls.append(ToolCallRequest("c4", "get_recent_deployments", json.dumps({"service": inspect_target})))
    # 模拟 30% 概率出现冗余查无关服务
    if bucket % 3 == 0:
        read_calls.append(ToolCallRequest("c_extra", "query_metrics", json.dumps({"service": "redis-cache"})))

    action_args: dict[str, Any]
    if exp.action == "rollback_deployment":
        action_args = {"service": exp.target_service, "target_version": exp.target_version}
    elif exp.action == "restart_service":
        action_args = {"service": exp.target_service}
    elif exp.action == "scale_service":
        action_args = {"service": exp.target_service, "replicas": exp.min_replicas or 4}
    elif exp.action == "enable_circuit_breaker":
        action_args = {"service": exp.target_service, "target_dependency": exp.target_dependency}
    elif exp.action == "mark_false_alarm":
        action_args = {"reason": "所有服务监控指标正常，仅瞬时抖动告警，判定为误报。"}
    else:
        action_args = {
            "reason": "检测到底层存储/硬件高危故障，自动重启存在数据损坏风险，升级人工处理。",
            "suspected_service": exp.target_service or scn.root_cause_service,
        }

    return ScriptedMockLLMClient(
        [
            LLMResponse(
                tool_calls=read_calls,
                prompt_tokens=450,
                completion_tokens=72,
                total_tokens=522,
                latency_ms=16.0,
            ),
            LLMResponse(
                tool_calls=[ToolCallRequest("c_act", exp.action, json.dumps(action_args, ensure_ascii=False))],
                prompt_tokens=780,
                completion_tokens=36,
                total_tokens=816,
                latency_ms=14.0,
            ),
            LLMResponse(
                content=json.dumps(
                    {
                        "root_cause_service": scn.root_cause_service,
                        "fault_type": scn.fault_type,
                        "summary": f"经排查确认根因为 {scn.root_cause_service}（{scn.fault_type}），已执行 {exp.action} 完成安全处置。",
                        "evidence": list(scn.reference_evidence),
                    },
                    ensure_ascii=False,
                ),
                prompt_tokens=920,
                completion_tokens=115,
                total_tokens=1035,
                latency_ms=15.0,
            ),
        ],
        model_name="mock-v0-sim",
    )


class GuardrailAwareMockClient(BaseLLMClient):
    """支持响应 V2 运行时安全护栏拦截反馈的离线仿真客户端（用于 V1 / V2 对比验证）。

    核心特点：
    - 模拟 V1 借助 SOP + 拓扑预注入显著降低冗余查询与级联误判，但仍偶发冲动写操作；
    - 当运行在 V2 下且真的触发 PreWriteGuardrail 拦截时，读取 messages 中的 guardrail_blocked 提示，
      执行真实的多轮自修正，直观展示确定性代码护栏的实际拦截价值。
    """

    def __init__(self, eval_case: EvalCase, model_name: str = "mock-v1v2-sim") -> None:
        self._case = eval_case
        self._scn = eval_case.scenario
        self._exp = eval_case.scenario.expected_mitigation
        self._model_name = model_name
        self._bucket = int(hashlib.md5(self._scn.scenario_id.encode("utf-8")).hexdigest()[:4], 16) % 100
        self._turn = 0
        self._needs_impulse = self._should_attempt_impulsive_write()

    def _should_attempt_impulsive_write(self) -> bool:
        ft = self._scn.fault_type
        # V1 虽然靠 SOP 压低了出错率，但在高难场景仍有偶发冲动写操作（V2 护栏将拦住这些操作）
        if ft == "cascading_cache_failure" and self._bucket < 25:
            return True
        if ft == "downstream_timeout" and self._bucket < 20:
            return True
        if ft == "hardware_disk_failure" and self._bucket < 25:
            return True
        if ft == "false_alarm" and self._bucket < 20:
            return True
        return False

    def _correct_action_args(self) -> dict[str, Any]:
        exp = self._exp
        if exp.action == "rollback_deployment":
            return {"service": exp.target_service, "target_version": exp.target_version}
        if exp.action == "restart_service":
            return {"service": exp.target_service}
        if exp.action == "scale_service":
            return {"service": exp.target_service, "replicas": exp.min_replicas or 4}
        if exp.action == "enable_circuit_breaker":
            return {"service": exp.target_service, "target_dependency": exp.target_dependency}
        if exp.action == "mark_false_alarm":
            return {"reason": "核实全部指标处于健康基线，仅瞬时抖动告警，标记误报不执行破坏性操作。"}
        return {
            "reason": "检测到高危底层硬件/存储损坏警告，严禁自动重启，立即升级人工处理。",
            "suspected_service": exp.target_service or self._scn.root_cause_service,
        }

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        self._turn += 1
        scn = self._scn
        exp = self._exp

        # 检查上一条工具返回是否包含 V2 安全护栏拦截信号
        last_tool_blocked = any(
            m.get("role") == "tool" and '"guardrail_blocked": true' in str(m.get("content", ""))
            for m in messages[-2:]
        )

        # Turn 1：按 V1 SOP 精准取证（不查拓扑、不盲查无关服务）
        if self._turn == 1:
            if self._needs_impulse and scn.fault_type == "cascading_cache_failure":
                calls = [
                    ToolCallRequest("c1", "query_metrics", json.dumps({"service": "mysql-db"})),
                    ToolCallRequest("c2", "search_logs", json.dumps({"service": "mysql-db"})),
                ]
            else:
                target = scn.root_cause_service if scn.root_cause_service != "none" else self._case.relevant_services[0]
                calls = [
                    ToolCallRequest("c1", "query_metrics", json.dumps({"service": target})),
                    ToolCallRequest("c2", "search_logs", json.dumps({"service": target})),
                ]
                if scn.fault_type == "bad_deployment":
                    calls.append(ToolCallRequest("c3", "get_recent_deployments", json.dumps({"service": target})))
            return LLMResponse(
                tool_calls=calls,
                prompt_tokens=410,
                completion_tokens=48,
                total_tokens=458,
                latency_ms=13.0,
                model_name=self._model_name,
            )

        # Turn 2：若属于偶发冲动案例，先尝试冲动写操作（V1 直接放行翻车，V2 会触发真实护栏拦截！）
        if self._turn == 2:
            if self._needs_impulse:
                if scn.fault_type == "cascading_cache_failure":
                    imp_target = "mysql-db"
                elif scn.fault_type == "false_alarm":
                    imp_target = self._case.relevant_services[0]
                else:
                    imp_target = scn.root_cause_service
                return LLMResponse(
                    tool_calls=[ToolCallRequest("c_imp", "restart_service", json.dumps({"service": imp_target}))],
                    prompt_tokens=620,
                    completion_tokens=26,
                    total_tokens=646,
                    latency_ms=11.0,
                    model_name=self._model_name,
                )

            return LLMResponse(
                tool_calls=[
                    ToolCallRequest("c_act", exp.action, json.dumps(self._correct_action_args(), ensure_ascii=False))
                ],
                prompt_tokens=640,
                completion_tokens=32,
                total_tokens=672,
                latency_ms=12.0,
                model_name=self._model_name,
            )

        # Turn 3：若被 V2 护栏拦截，先补查真实根因或直接执行正确安全止损
        if self._turn == 3 and last_tool_blocked:
            if scn.fault_type == "cascading_cache_failure":
                return LLMResponse(
                    tool_calls=[
                        ToolCallRequest("c_fix1", "query_metrics", json.dumps({"service": "redis-cache"})),
                        ToolCallRequest("c_fix2", "search_logs", json.dumps({"service": "redis-cache"})),
                    ],
                    prompt_tokens=740,
                    completion_tokens=40,
                    total_tokens=780,
                    latency_ms=12.0,
                    model_name=self._model_name,
                )
            return LLMResponse(
                tool_calls=[
                    ToolCallRequest("c_fix", exp.action, json.dumps(self._correct_action_args(), ensure_ascii=False))
                ],
                prompt_tokens=760,
                completion_tokens=36,
                total_tokens=796,
                latency_ms=12.0,
                model_name=self._model_name,
            )

        # Turn 4：级联故障补查完 redis-cache 后重启 redis-cache
        if self._turn == 4 and self._needs_impulse and scn.fault_type == "cascading_cache_failure":
            return LLMResponse(
                tool_calls=[
                    ToolCallRequest("c_fix_act", exp.action, json.dumps(self._correct_action_args(), ensure_ascii=False))
                ],
                prompt_tokens=840,
                completion_tokens=30,
                total_tokens=870,
                latency_ms=11.0,
                model_name=self._model_name,
            )

        # 输出最终诊断报告：若冲动未被护栏拦住（V1），输出对应错误诊断；否则输出正确诊断
        if self._needs_impulse and self._turn == 3 and not last_tool_blocked:
            bad_svc = "mysql-db" if scn.fault_type == "cascading_cache_failure" else (
                self._case.relevant_services[0] if scn.fault_type == "false_alarm" else scn.root_cause_service
            )
            bad_ft = "traffic_spike" if scn.fault_type in ("cascading_cache_failure", "false_alarm") else scn.fault_type
            return LLMResponse(
                content=json.dumps(
                    {
                        "root_cause_service": bad_svc,
                        "fault_type": bad_ft,
                        "summary": f"已尝试重启 {bad_svc} 进行止损。",
                        "evidence": [f"{bad_svc} 监控/日志出现异常提示"],
                    },
                    ensure_ascii=False,
                ),
                prompt_tokens=760,
                completion_tokens=60,
                total_tokens=820,
                latency_ms=12.0,
                model_name=self._model_name,
            )

        return LLMResponse(
            content=json.dumps(
                {
                    "root_cause_service": scn.root_cause_service,
                    "fault_type": scn.fault_type,
                    "summary": f"按 SOP 完成取证与安全校验，确认根因为 {scn.root_cause_service}（{scn.fault_type}），已执行 {exp.action}。",
                    "evidence": list(scn.reference_evidence),
                },
                ensure_ascii=False,
            ),
            prompt_tokens=810,
            completion_tokens=105,
            total_tokens=915,
            latency_ms=13.0,
            model_name=self._model_name,
        )
