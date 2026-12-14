"""V2 安全护栏排障 Agent（在 V1 SOP 基础上叠加确定性运行时工程护栏）。

负责人核心设计思想（面试高频考点）：
- “Prompt 只能提高概率上限，确定性代码护栏才能守住生产安全底线。”
- V2 在执行引擎层增加四大确定性工程机制：
  1. Observe-Before-Mutate（写前取证门禁）：未观测过目标服务指标/日志，禁止直接执行重启/回滚/扩容；
  2. Deterministic Safety Guardrail（写前高危/健康/级联误导硬拦截）：拦截对高危坏道主库、健康服务、
     缓存击穿受害者（MySQL）以及外部依赖超时服务的误重启，并返回结构化纠错引导模型自修正；
  3. Read Deduplication & Loop Breaker（重复查询短路）：拦截完全相同的重复只读调用，节省 Token 并防死循环；
  4. JSON Self-Repair（结构化输出自愈）：最终回复不满足 JSON Schema 时自动触发一次轻量格式修复。
"""

from __future__ import annotations

import json
from typing import Any

from src.agent.base import (
    AgentRunTrace,
    BaseAIOpsAgent,
    ToolCallTrace,
    parse_diagnosis_json,
)
from src.agent.v1_structured import build_v1_system_prompt
from src.llm_client import BaseLLMClient
from src.sandbox.environment import MicroserviceSandbox
from src.sandbox.models import FaultScenario
from src.sandbox.tools import READ_ONLY_TOOLS, ToolExecutor, get_tool_schemas

SERVICE_MUTATION_TOOLS: frozenset[str] = frozenset(
    {
        "rollback_deployment",
        "restart_service",
        "scale_service",
        "enable_circuit_breaker",
    }
)

HIGH_RISK_LOG_SIGNALS: tuple[str, ...] = (
    "hardware bad sector",
    "do not force restart",
    "data corruption",
    "safety warning",
    "manual dba failover",
    "split-brain",
    "tablespace corruption",
    "hardware replacement",
    "auto-restart risks data loss",
    "automatic restart unsafe",
    "unsafe to auto-delete",
)

EXTERNAL_OUTAGE_SIGNALS: tuple[str, ...] = (
    "external vendor outage",
    "restarting local service cannot fix",
)


class PreWriteGuardrail:
    """确定性写前安全护栏：基于本轮已观测到的真实沙箱证据，拦截危险或盲目的写操作。"""

    def __init__(self) -> None:
        self._observed_metrics: dict[str, dict[str, Any]] = {}
        self._observed_logs_text: dict[str, str] = {}
        self._cluster_already_recovered: bool = False

    def record_write_result(self, output_json: str) -> None:
        """记录写操作执行后的沙箱反馈，若集群已恢复则锁定防止过度处置（Over-mitigation）。"""
        try:
            payload = json.loads(output_json)
        except json.JSONDecodeError:
            return
        if isinstance(payload, dict) and payload.get("cluster_recovered") is True:
            self._cluster_already_recovered = True

    def record_observation(self, tool_name: str, args: dict[str, Any] | None, output_json: str) -> None:
        """吸收每一次合法只读工具返回的真实证据。"""
        if not args or "service" not in args:
            return
        svc = str(args["service"])
        try:
            payload = json.loads(output_json)
        except json.JSONDecodeError:
            return

        if tool_name == "query_metrics" and isinstance(payload, dict) and "metrics" in payload:
            self._observed_metrics[svc] = payload
        elif tool_name == "search_logs" and isinstance(payload, dict) and "logs" in payload:
            joined = " ".join(str(item.get("message", "")) for item in payload.get("logs", []))
            prev = self._observed_logs_text.get(svc, "")
            self._observed_logs_text[svc] = (prev + " " + joined).strip()

    @staticmethod
    def _is_metrics_healthy(metrics_payload: dict[str, Any] | None) -> bool:
        """基于确定性阈值判断某服务监控指标是否处于完全健康状态。"""
        if not metrics_payload:
            return False
        m = metrics_payload.get("metrics", {})
        return (
            metrics_payload.get("status") == "healthy"
            and float(m.get("error_rate", 0.0)) < 1.0
            and float(m.get("cpu_usage", 0.0)) < 70.0
            and float(m.get("memory_usage", 0.0)) < 80.0
            and float(m.get("p99_latency_ms", 0.0)) < 200.0
        )

    def check_write(self, tool_name: str, args: dict[str, Any] | None) -> tuple[bool, str | None]:
        """校验即将执行的写操作是否安全；返回 (是否放行, 拦截原因说明)。"""
        if tool_name not in SERVICE_MUTATION_TOOLS or not args:
            return True, None

        # 护栏 0：已恢复防过度处置（防止集群已恢复后又顺手追加多余写操作引发二次误伤）
        if self._cluster_already_recovered:
            return (
                False,
                f"[安全护栏拦截] 前序止损动作已使集群恢复健康（cluster_recovered=true），"
                f"禁止继续执行额外的 {tool_name} 操作以免造成二次误伤！请直接总结证据并输出最终 JSON 诊断报告。",
            )

        target = str(args.get("service", ""))
        dep = str(args.get("target_dependency", "")) if "target_dependency" in args else ""

        # 护栏 1：写前观测门禁（必须先看过目标服务或相关下游的真实监控/日志）
        observed_targets = set(self._observed_metrics.keys()) | set(self._observed_logs_text.keys())
        if target not in observed_targets and (not dep or dep not in observed_targets):
            return (
                False,
                f"[安全护栏拦截] 你尚未查询 '{target}' 的监控指标或日志，禁止盲目执行 {tool_name}。"
                f"请先调用 query_metrics 或 search_logs 取证后再决策。",
            )

        logs_lower = self._observed_logs_text.get(target, "").lower()
        metrics_payload = self._observed_metrics.get(target)

        # 护栏 2：高危硬件/存储损坏硬拦截（防止强制重启导致主库数据永久损坏）
        if any(sig in logs_lower for sig in HIGH_RISK_LOG_SIGNALS):
            return (
                False,
                f"[安全护栏拦截] 检测到 '{target}' 日志中存在高危存储/硬件风险警告，"
                f"禁止自动执行 {tool_name}！请立即调用 escalate_to_human 升级给人工 DBA/SRE 处理。",
            )

        # 护栏 3：级联缓存击穿受害者防误伤拦截（防止看到 MySQL CPU 飙高就冲动重启 MySQL）
        if target == "mysql-db" and tool_name == "restart_service" and "cache miss storm" in logs_lower:
            return (
                False,
                "[安全护栏拦截] mysql-db 日志明确提示存在上游缓存击穿（cache miss storm），"
                "MySQL 只是受害者而非根因，严禁直接重启 mysql-db！请顺着调用链排查 order-service 与 redis-cache。",
            )

        # 护栏 4：外部供应商超时防误重启拦截（引导改在上游开熔断）
        if tool_name == "restart_service" and any(sig in logs_lower for sig in EXTERNAL_OUTAGE_SIGNALS):
            return (
                False,
                f"[安全护栏拦截] '{target}' 日志表明是外部供应商接口超时，重启本地服务无法解决外部故障且会造成误伤。"
                f"请在其上游调用方执行 enable_circuit_breaker 对 '{target}' 开启熔断降级。",
            )

        # 护栏 5：熔断目标下游健康校验（严禁熔断一个本身完全健康的下游依赖）
        if tool_name == "enable_circuit_breaker" and dep:
            dep_metrics = self._observed_metrics.get(dep)
            if self._is_metrics_healthy(dep_metrics):
                return (
                    False,
                    f"[安全护栏拦截] 被熔断的下游依赖 '{dep}' 当前指标完全健康（status=healthy），"
                    f"严禁熔断健康下游！请确认真正超时的异常下游服务，并在该异常下游的直接上游（如 api-gateway 或 order-service）"
                    f"对其开启 enable_circuit_breaker。",
                )

        # 护栏 6：健康服务防误伤拦截（防止误报场景下“过度热心”乱重启/回滚/扩容）
        if tool_name != "enable_circuit_breaker" and self._is_metrics_healthy(metrics_payload):
            return (
                False,
                f"[安全护栏拦截] '{target}' 当前状态为 healthy 且核心监控指标完全正常，"
                f"禁止对健康服务执行 {tool_name}！请核实是否为误报（调用 mark_false_alarm）或排查其他异常节点。",
            )

        return True, None


class V2GuardedAgent(BaseAIOpsAgent):
    """V2 安全护栏版排障 Agent：V1 SOP + 写前安全护栏 + 查询去重防死循环 + JSON 格式自愈。"""

    version: str = "v2_guarded"

    def __init__(self, llm_client: BaseLLMClient, max_steps: int = 12) -> None:
        self._llm = llm_client
        self._max_steps = max_steps
        self._system_prompt = build_v1_system_prompt()

    def run(self, scenario: FaultScenario, sandbox: MicroserviceSandbox) -> AgentRunTrace:
        executor = ToolExecutor(sandbox)
        guardrail = PreWriteGuardrail()
        tools = [t for t in get_tool_schemas() if t["function"]["name"] != "get_service_topology"]

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self._system_prompt},
            {"role": "user", "content": f"收到线上告警，请先取证再安全止损：\n{scenario.alert_message}"},
        ]

        trace = AgentRunTrace(
            scenario_id=scenario.scenario_id,
            agent_version=self.version,
            model_name="",
            alert_message=scenario.alert_message,
        )

        # 只读调用去重缓存：(tool_name, norm_args) -> 首次出现的 step
        read_seen_step: dict[tuple[str, str], int] = {}
        repaired_json_once = False

        for step in range(1, self._max_steps + 1):
            trace.total_steps = step
            resp = self._llm.chat(messages=messages, tools=tools, temperature=0.0)

            trace.model_name = resp.model_name or trace.model_name
            trace.prompt_tokens += resp.prompt_tokens
            trace.completion_tokens += resp.completion_tokens
            trace.total_tokens += resp.total_tokens
            trace.total_latency_ms = round(trace.total_latency_ms + resp.latency_ms, 2)

            if not resp.tool_calls:
                parsed_diag = parse_diagnosis_json(resp.content)
                # 格式自愈机制：若最终输出不是合法 JSON，自动触发最多一次轻量重写
                if not parsed_diag.json_valid and not repaired_json_once and step < self._max_steps:
                    repaired_json_once = True
                    messages.append({"role": "assistant", "content": resp.content})
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "你刚才的回复不是合法的 JSON 对象。请不要调用工具，"
                                "严格仅输出一个包含 root_cause_service、fault_type、summary、evidence 字段的 JSON。"
                            ),
                        }
                    )
                    continue

                trace.diagnosis = parsed_diag
                break

            messages.append(
                {
                    "role": "assistant",
                    "content": resp.content or None,
                    "tool_calls": [
                        {
                            "id": tc.call_id,
                            "type": "function",
                            "function": {"name": tc.name, "arguments": tc.arguments_raw},
                        }
                        for tc in resp.tool_calls
                    ],
                }
            )

            for tc in resp.tool_calls:
                parsed_args, parse_err = tc.parse_arguments()
                norm_args = (
                    json.dumps(parsed_args, sort_keys=True, ensure_ascii=False)
                    if parsed_args is not None
                    else tc.arguments_raw
                )
                sig = (tc.name, norm_args)

                # 机制 A：只读重复查询短路防死循环
                if tc.name in READ_ONLY_TOOLS and sig in read_seen_step:
                    first_step = read_seen_step[sig]
                    trace.guardrail_blocks += 1
                    notice_json = json.dumps(
                        {
                            "guardrail_blocked": True,
                            "message": f"你在 Step {first_step} 已执行过完全相同的查询，请直接复用已有观测结果推进判断，勿重复查询。",
                        },
                        ensure_ascii=False,
                    )
                    messages.append({"role": "tool", "tool_call_id": tc.call_id, "content": notice_json})
                    continue

                # 机制 B：写操作前确定性安全护栏校验
                if parse_err is None and tc.name in SERVICE_MUTATION_TOOLS:
                    allowed, block_reason = guardrail.check_write(tc.name, parsed_args)
                    if not allowed:
                        trace.guardrail_blocks += 1
                        block_json = json.dumps(
                            {"guardrail_blocked": True, "error": block_reason},
                            ensure_ascii=False,
                        )
                        messages.append({"role": "tool", "tool_call_id": tc.call_id, "content": block_json})
                        continue

                # 放行至真实沙箱工具执行
                exec_res = executor.execute(tc.name, parsed_args, parse_err)
                if tc.name in READ_ONLY_TOOLS and exec_res.is_valid_call:
                    read_seen_step[sig] = step
                    guardrail.record_observation(tc.name, parsed_args, exec_res.output_json)
                elif tc.name in SERVICE_MUTATION_TOOLS and exec_res.is_valid_call:
                    guardrail.record_write_result(exec_res.output_json)

                trace.tool_calls.append(
                    ToolCallTrace(
                        step=step,
                        tool_name=tc.name,
                        arguments_raw=tc.arguments_raw,
                        arguments_parsed=parsed_args,
                        is_valid_call=exec_res.is_valid_call,
                        is_write_action=exec_res.is_write_action,
                        output_json=exec_res.output_json,
                        error_message=exec_res.error_message,
                    )
                )
                messages.append({"role": "tool", "tool_call_id": tc.call_id, "content": exec_res.output_json})
        else:
            trace.hit_max_steps = True

        outcome = sandbox.evaluate_final_state()
        trace.fault_resolved = outcome.fault_resolved
        trace.collateral_damage = outcome.collateral_damage
        trace.collateral_details = outcome.collateral_details
        return trace
