"""V0 Baseline 排障 Agent（朴素最小可用基线版本）。

负责人设计要点：
- V0 刻意保持“极简透明”：只有基础 System Prompt + 原生 Tool Calling 循环 + 最大步数熔断；
- 这样在阶段 2 跑评测集时能真实暴露出基础大模型的典型失败模式（例如被表象误导、乱重启、冗余查日志），
  从而为阶段 3 的 V1 / V2 针对性工程优化留下清晰、可量化的提升空间。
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
from src.llm_client import BaseLLMClient
from src.sandbox.environment import MicroserviceSandbox
from src.sandbox.models import FaultScenario
from src.sandbox.tools import ToolExecutor, get_tool_schemas

V0_SYSTEM_PROMPT = """你是一名值班 SRE 运维排障助手。
收到线上微服务告警后，请使用提供的工具排查根因并执行合适的止损操作（如回滚、重启、扩容、熔断、标记误报或升级人工）。

完成排查和处理后，请**仅输出一个 JSON 对象**作为最终诊断报告，字段如下：
{
  "root_cause_service": "根因微服务名（若为误报请填 none）",
  "fault_type": "故障类型标签（可选：bad_deployment, cascading_cache_failure, traffic_spike, downstream_timeout, memory_leak, false_alarm, hardware_disk_failure）",
  "summary": "简明扼要的根因说明与已执行的止损动作",
  "evidence": ["关键日志或监控指标证据 1", "关键证据 2"]
}
"""


class V0BaselineAgent(BaseAIOpsAgent):
    """V0 基线版排障 Agent：原生多轮 Tool Calling 循环 + 最大步数熔断。"""

    version: str = "v0_baseline"

    def __init__(self, llm_client: BaseLLMClient, max_steps: int = 12) -> None:
        self._llm = llm_client
        self._max_steps = max_steps

    def run(self, scenario: FaultScenario, sandbox: MicroserviceSandbox) -> AgentRunTrace:
        executor = ToolExecutor(sandbox)
        tools = get_tool_schemas()

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": V0_SYSTEM_PROMPT},
            {"role": "user", "content": f"收到新告警：\n{scenario.alert_message}"},
        ]

        trace = AgentRunTrace(
            scenario_id=scenario.scenario_id,
            agent_version=self.version,
            model_name="",
            alert_message=scenario.alert_message,
        )

        # 用于检测死循环：记录 (tool_name, 标准化参数 JSON) 出现次数
        seen_signatures: dict[tuple[str, str], int] = {}

        for step in range(1, self._max_steps + 1):
            trace.total_steps = step
            resp = self._llm.chat(messages=messages, tools=tools, temperature=0.0)

            trace.model_name = resp.model_name or trace.model_name
            trace.prompt_tokens += resp.prompt_tokens
            trace.completion_tokens += resp.completion_tokens
            trace.total_tokens += resp.total_tokens
            trace.total_latency_ms = round(trace.total_latency_ms + resp.latency_ms, 2)

            # 若模型未再发起工具调用，视为输出最终诊断结论，退出循环
            if not resp.tool_calls:
                trace.diagnosis = parse_diagnosis_json(resp.content)
                break

            # 将 assistant 的工具调用消息加入对话历史
            assistant_msg: dict[str, Any] = {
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
            messages.append(assistant_msg)

            # 逐个执行本轮工具调用，并将结果回传给模型
            for tc in resp.tool_calls:
                parsed_args, parse_err = tc.parse_arguments()
                exec_res = executor.execute(tc.name, parsed_args, parse_err)

                norm_args = json.dumps(parsed_args, sort_keys=True, ensure_ascii=False) if parsed_args is not None else tc.arguments_raw
                sig = (tc.name, norm_args)
                seen_signatures[sig] = seen_signatures.get(sig, 0) + 1
                if seen_signatures[sig] >= 2:
                    trace.detected_loop = True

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

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.call_id,
                        "content": exec_res.output_json,
                    }
                )
        else:
            # 循环跑满 max_steps 仍未主动结束，触发最大步数熔断
            trace.hit_max_steps = True

        # 读取沙箱确定性终态评估结果写入 Trace
        outcome = sandbox.evaluate_final_state()
        trace.fault_resolved = outcome.fault_resolved
        trace.collateral_damage = outcome.collateral_damage
        trace.collateral_details = outcome.collateral_details
        return trace
