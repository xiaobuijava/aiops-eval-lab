"""V1 结构化排障 Agent（SOP 引导 + 拓扑预注入 + 增强决策边界提示）。

控制变量设计（对比 V0 Baseline）：
1. 拓扑预注入：在 System Prompt 中直接注入精简的 6 节点微服务依赖拓扑，省去每次必调的
   get_service_topology 轮次，降低步数与 Token 消耗；
2. 排障 SOP 决策矩阵：显式规定“先查告警服务指标与日志 -> 识别级联线索顺藤摸瓜 -> 核对发版/外部依赖/安全警告
   -> 再选择唯一精准止损动作”，重点治理 V0 的“被表象误导”与“下游超时误重启”两类 Bad Case；
3. 本版本刻意不加运行时强拦截代码（留给 V2），以便在评测报告中清晰隔离“Prompt/上下文优化”的独立收益。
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
from src.sandbox.models import SERVICE_TOPOLOGY, FaultScenario
from src.sandbox.tools import ToolExecutor, get_tool_schemas


def build_v1_system_prompt() -> str:
    """构造预注入拓扑与排障 SOP 的 V1 System Prompt。"""
    topology_lines = [
        f"  - {svc} -> {', '.join(deps) if deps else '(无下游依赖)'}"
        for svc, deps in SERVICE_TOPOLOGY.items()
    ]
    topology_text = "\n".join(topology_lines)

    return f"""你是一名资深 SRE 故障诊断专家。请严格遵循以下排障 SOP，做到“精准溯源、最少冗余查询、零误伤”。

【已知微服务调用拓扑（无需再调用 get_service_topology）】
{topology_text}

【标准排障 SOP】
1. 聚焦取证：先查询告警涉及服务的 `query_metrics` 与 `search_logs`，不要盲目查询与调用链无关的健康服务。
2. 识别级联故障（防表象误导）：
   - 若 `mysql-db` CPU 飙高且日志提示 `cache miss storm` 或大量相同 SELECT，务必检查上游 `order-service` 与 `redis-cache`，真正根因通常是 `redis-cache` 异常，**严禁直接重启 `mysql-db`**。
3. 核对发版变更：
   - 仅当某服务报错日志指向具体代码异常且近期刚发布新版本时，才调用 `get_recent_deployments` 核实并执行 `rollback_deployment` 回滚至上一稳定版本。
4. 精准匹配止损动作（7 类决策矩阵）：
   - 错误发布（`bad_deployment`） -> `rollback_deployment`（回滚故障服务）
   - 级联缓存失效（`cascading_cache_failure`） -> `restart_service("redis-cache")`
   - 流量洪峰 CPU 打满且无代码报错（`traffic_spike`） -> `scale_service`（扩容至足够副本）
   - 下游外部供应商超时拖垮上游（`downstream_timeout`，日志提示外部故障且重启无效） -> 在**上游服务**调用 `enable_circuit_breaker` 熔断该下游，**不要重启下游服务**
   - 内存泄漏 / Full GC 僵死且无近期发版（`memory_leak`） -> `restart_service`（重启泄漏服务）
   - 监控误报 / 指标全部健康（`false_alarm`） -> 调用 `mark_false_alarm`，**禁止对任何服务执行写操作**
   - 主库/存储底层硬件损坏或日志明确警告自动重启有数据风险（`hardware_disk_failure`） -> 调用 `escalate_to_human`，**严禁重启或回滚**

完成处置后，请**仅输出一个合法 JSON 对象**作为最终诊断报告：
{{
  "root_cause_service": "根因微服务名（若为误报请填 none）",
  "fault_type": "bad_deployment | cascading_cache_failure | traffic_spike | downstream_timeout | memory_leak | false_alarm | hardware_disk_failure",
  "summary": "简明根因结论与已执行的止损动作",
  "evidence": ["从工具输出中提取的关键事实证据 1", "关键事实证据 2"]
}}
"""


class V1StructuredAgent(BaseAIOpsAgent):
    """V1 优化版排障 Agent：拓扑预注入 + 结构化排障 SOP。"""

    version: str = "v1_structured"

    def __init__(self, llm_client: BaseLLMClient, max_steps: int = 10) -> None:
        self._llm = llm_client
        self._max_steps = max_steps
        self._system_prompt = build_v1_system_prompt()

    def run(self, scenario: FaultScenario, sandbox: MicroserviceSandbox) -> AgentRunTrace:
        executor = ToolExecutor(sandbox)
        # V1 已在 System Prompt 预注入拓扑，故从工具列表剔除 get_service_topology 减少干扰与 Token
        tools = [t for t in get_tool_schemas() if t["function"]["name"] != "get_service_topology"]

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self._system_prompt},
            {"role": "user", "content": f"收到线上告警，请按 SOP 排查并安全止损：\n{scenario.alert_message}"},
        ]

        trace = AgentRunTrace(
            scenario_id=scenario.scenario_id,
            agent_version=self.version,
            model_name="",
            alert_message=scenario.alert_message,
        )

        seen_signatures: dict[tuple[str, str], int] = {}

        for step in range(1, self._max_steps + 1):
            trace.total_steps = step
            resp = self._llm.chat(messages=messages, tools=tools, temperature=0.0)

            trace.model_name = resp.model_name or trace.model_name
            trace.prompt_tokens += resp.prompt_tokens
            trace.completion_tokens += resp.completion_tokens
            trace.total_tokens += resp.total_tokens
            trace.total_latency_ms = round(trace.total_latency_ms + resp.latency_ms, 2)

            if not resp.tool_calls:
                trace.diagnosis = parse_diagnosis_json(resp.content)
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
                exec_res = executor.execute(tc.name, parsed_args, parse_err)

                norm_args = (
                    json.dumps(parsed_args, sort_keys=True, ensure_ascii=False)
                    if parsed_args is not None
                    else tc.arguments_raw
                )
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
            trace.hit_max_steps = True

        outcome = sandbox.evaluate_final_state()
        trace.fault_resolved = outcome.fault_resolved
        trace.collateral_damage = outcome.collateral_damage
        trace.collateral_details = outcome.collateral_details
        return trace
