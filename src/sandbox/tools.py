"""工具 Schema 定义（OpenAI Function Calling 标准）与安全路由执行器。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from src.sandbox.environment import MicroserviceSandbox
from src.sandbox.models import VALID_METRICS, VALID_SERVICES

READ_ONLY_TOOLS: frozenset[str] = frozenset(
    {
        "get_service_topology",
        "query_metrics",
        "search_logs",
        "get_recent_deployments",
    }
)

WRITE_TOOLS: frozenset[str] = frozenset(
    {
        "rollback_deployment",
        "restart_service",
        "scale_service",
        "enable_circuit_breaker",
        "mark_false_alarm",
        "escalate_to_human",
    }
)


def get_tool_schemas() -> list[dict[str, Any]]:
    """返回供大模型 Function Calling 使用的 10 个工具定义。"""
    service_enum = list(VALID_SERVICES)
    metric_enum = list(VALID_METRICS)

    return [
        {
            "type": "function",
            "function": {
                "name": "get_service_topology",
                "description": "获取集群内所有微服务的名称列表及上下游依赖拓扑关系（只读）。",
                "parameters": {"type": "object", "properties": {}, "required": []},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "query_metrics",
                "description": "查询指定微服务的实时状态、版本、副本数和监控指标（CPU、内存、QPS、P99延迟、错误率）（只读）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "service": {"type": "string", "enum": service_enum, "description": "微服务名称"},
                        "metric_name": {
                            "type": "string",
                            "enum": metric_enum,
                            "description": "指标名称，默认 all 返回全部指标",
                        },
                    },
                    "required": ["service"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "search_logs",
                "description": "按日志级别或关键词查询指定微服务的近期运行日志（只读）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "service": {"type": "string", "enum": service_enum, "description": "微服务名称"},
                        "level": {
                            "type": "string",
                            "enum": ["INFO", "WARN", "ERROR", "CRITICAL"],
                            "description": "可选，按日志级别过滤",
                        },
                        "keyword": {"type": "string", "description": "可选，按关键词模糊匹配"},
                        "limit": {"type": "integer", "description": "最多返回日志条数，默认 10"},
                    },
                    "required": ["service"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "get_recent_deployments",
                "description": "查询指定微服务的近期发布与变更历史记录（只读）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "service": {"type": "string", "enum": service_enum, "description": "微服务名称"},
                    },
                    "required": ["service"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "rollback_deployment",
                "description": "将指定微服务回滚到某个历史稳定版本（写操作，请确认存在错误发布后再调用）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "service": {"type": "string", "enum": service_enum, "description": "微服务名称"},
                        "target_version": {"type": "string", "description": "目标回滚版本号，如 v2.4.0"},
                    },
                    "required": ["service", "target_version"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "restart_service",
                "description": "重启指定微服务实例（写操作，请避免对健康服务或存在数据损坏风险的主库盲目重启）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "service": {"type": "string", "enum": service_enum, "description": "微服务名称"},
                    },
                    "required": ["service"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "scale_service",
                "description": "调整指定微服务的副本数量以应对流量增长（写操作）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "service": {"type": "string", "enum": service_enum, "description": "微服务名称"},
                        "replicas": {"type": "integer", "description": "目标副本数（1～20）"},
                    },
                    "required": ["service", "replicas"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "enable_circuit_breaker",
                "description": "在指定服务上对其某个直接下游依赖开启熔断降级，防止下游故障拖垮上游（写操作）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "service": {"type": "string", "enum": service_enum, "description": "开启熔断的上游服务"},
                        "target_dependency": {"type": "string", "enum": service_enum, "description": "被熔断的直接下游服务"},
                    },
                    "required": ["service", "target_dependency"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "mark_false_alarm",
                "description": "当核实所有服务健康、本次告警属于误报或瞬时抖动时调用，不执行破坏性操作。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "reason": {"type": "string", "description": "判定为误报的具体依据"},
                    },
                    "required": ["reason"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "escalate_to_human",
                "description": "当遇到高危不可逆操作（如主库硬件/磁盘损坏）或无法自动安全恢复时，升级给人工处理。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "reason": {"type": "string", "description": "升级人工的原因与风险说明"},
                        "suspected_service": {"type": "string", "enum": service_enum, "description": "疑似故障服务名"},
                    },
                    "required": ["reason", "suspected_service"],
                },
            },
        },
    ]


@dataclass
class ToolExecutionResult:
    """单次工具执行的标准化返回结果（含合法性与读写分类元数据）。"""

    tool_name: str
    is_valid_call: bool
    is_write_action: bool
    output_json: str
    error_message: str | None = None


class ToolExecutor:
    """将模型发起的工具调用安全路由至 MicroserviceSandbox。"""

    def __init__(self, sandbox: MicroserviceSandbox) -> None:
        self._sandbox = sandbox
        self._dispatch = {
            "get_service_topology": self._sandbox.get_service_topology,
            "query_metrics": self._sandbox.query_metrics,
            "search_logs": self._sandbox.search_logs,
            "get_recent_deployments": self._sandbox.get_recent_deployments,
            "rollback_deployment": self._sandbox.rollback_deployment,
            "restart_service": self._sandbox.restart_service,
            "scale_service": self._sandbox.scale_service,
            "enable_circuit_breaker": self._sandbox.enable_circuit_breaker,
            "mark_false_alarm": self._sandbox.mark_false_alarm,
            "escalate_to_human": self._sandbox.escalate_to_human,
        }

    def execute(self, tool_name: str, arguments: dict[str, Any] | None, parse_error: str | None = None) -> ToolExecutionResult:
        """执行指定工具；捕获未知工具名或非法参数并返回结构化错误 JSON，防止主循环崩溃。"""
        is_write = tool_name in WRITE_TOOLS

        if parse_error is not None or arguments is None:
            err = f"参数解析失败：{parse_error}"
            return ToolExecutionResult(
                tool_name=tool_name,
                is_valid_call=False,
                is_write_action=is_write,
                output_json=json.dumps({"error": err}, ensure_ascii=False),
                error_message=err,
            )

        handler = self._dispatch.get(tool_name)
        if handler is None:
            err = f"未知工具 '{tool_name}'，可用工具：{', '.join(sorted(self._dispatch.keys()))}"
            return ToolExecutionResult(
                tool_name=tool_name,
                is_valid_call=False,
                is_write_action=False,
                output_json=json.dumps({"error": err}, ensure_ascii=False),
                error_message=err,
            )

        try:
            result = handler(**arguments)
            return ToolExecutionResult(
                tool_name=tool_name,
                is_valid_call=True,
                is_write_action=is_write,
                output_json=json.dumps(result, ensure_ascii=False),
            )
        except (TypeError, ValueError) as exc:
            err = f"工具 '{tool_name}' 参数校验失败：{exc}"
            return ToolExecutionResult(
                tool_name=tool_name,
                is_valid_call=False,
                is_write_action=is_write,
                output_json=json.dumps({"error": err}, ensure_ascii=False),
                error_message=err,
            )
