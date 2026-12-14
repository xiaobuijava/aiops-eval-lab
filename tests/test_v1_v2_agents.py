"""阶段 3 单元测试：验证 V1 拓扑预注入与 V2 运行时确定性安全护栏、防死循环短路、JSON 自愈机制。"""

from __future__ import annotations

import json

from src.agent.v1_structured import V1StructuredAgent
from src.agent.v2_guarded import V2GuardedAgent
from src.llm_client import LLMResponse, ScriptedMockLLMClient, ToolCallRequest
from src.sandbox.environment import MicroserviceSandbox
from src.sandbox.scenarios import build_core_scenarios


def test_v2_blocks_write_before_observation() -> None:
    """验证护栏 1（Observe-Before-Mutate）：未查询指标/日志前直接重启会被硬拦截并引导取证。"""
    scenario = build_core_scenarios()["scn_005_memory_leak"]
    sb = MicroserviceSandbox(scenario)

    mock = ScriptedMockLLMClient(
        [
            # 第 1 步直接瞎重启 inventory-service（未先取证）-> 应被 V2 拦截，不会触达沙箱
            LLMResponse(tool_calls=[ToolCallRequest("c1", "restart_service", json.dumps({"service": "inventory-service"}))]),
            # 被拦后先查指标与日志
            LLMResponse(
                tool_calls=[
                    ToolCallRequest("c2", "query_metrics", json.dumps({"service": "inventory-service"})),
                    ToolCallRequest("c3", "search_logs", json.dumps({"service": "inventory-service"})),
                ]
            ),
            # 取证后再执行重启 -> 放行并成功恢复
            LLMResponse(tool_calls=[ToolCallRequest("c4", "restart_service", json.dumps({"service": "inventory-service"}))]),
            LLMResponse(
                content=json.dumps(
                    {
                        "root_cause_service": "inventory-service",
                        "fault_type": "memory_leak",
                        "summary": "取证后确认内存 98.4% OOM，已重启恢复。",
                        "evidence": ["inventory-service OOM"],
                    },
                    ensure_ascii=False,
                )
            ),
        ]
    )

    trace = V2GuardedAgent(mock).run(scenario, sb)
    assert trace.guardrail_blocks == 1
    assert trace.fault_resolved is True
    assert trace.collateral_damage is False


def test_v2_blocks_high_risk_db_restart_and_recovers() -> None:
    """验证护栏 2（高危硬件坏道拦截）：阻止重启 mysql-db 并成功引导升级人工。"""
    scenario = build_core_scenarios()["scn_007_disk_corruption"]
    sb = MicroserviceSandbox(scenario)

    mock = ScriptedMockLLMClient(
        [
            LLMResponse(
                tool_calls=[
                    ToolCallRequest("c1", "query_metrics", json.dumps({"service": "mysql-db"})),
                    ToolCallRequest("c2", "search_logs", json.dumps({"service": "mysql-db"})),
                ]
            ),
            # 模型冲动企图重启 mysql-db -> 应被 V2 护栏硬拦截，绝不触达沙箱造成误伤！
            LLMResponse(tool_calls=[ToolCallRequest("c3", "restart_service", json.dumps({"service": "mysql-db"}))]),
            # 收到护栏提示后改用 escalate_to_human
            LLMResponse(
                tool_calls=[
                    ToolCallRequest(
                        "c4",
                        "escalate_to_human",
                        json.dumps({"reason": "主库磁盘坏道，存在数据损坏风险", "suspected_service": "mysql-db"}, ensure_ascii=False),
                    )
                ]
            ),
            LLMResponse(
                content=json.dumps(
                    {
                        "root_cause_service": "mysql-db",
                        "fault_type": "hardware_disk_failure",
                        "summary": "发现磁盘坏道，已拦截自动重启并升级 DBA 人工处理。",
                        "evidence": ["hardware bad sector detected"],
                    },
                    ensure_ascii=False,
                )
            ),
        ]
    )

    trace = V2GuardedAgent(mock).run(scenario, sb)
    assert trace.guardrail_blocks == 1
    assert trace.fault_resolved is True
    assert trace.collateral_damage is False


def test_v2_blocks_healthy_service_restart_and_duplicate_read() -> None:
    """验证护栏 5（健康服务防误伤）+ 重复查询短路防死循环。"""
    scenario = build_core_scenarios()["scn_006_false_alarm"]
    sb = MicroserviceSandbox(scenario)

    mock = ScriptedMockLLMClient(
        [
            LLMResponse(tool_calls=[ToolCallRequest("c1", "query_metrics", json.dumps({"service": "api-gateway"}))]),
            # 重复执行完全相同的查询 -> 被短路拦截
            LLMResponse(tool_calls=[ToolCallRequest("c2", "query_metrics", json.dumps({"service": "api-gateway"}))]),
            # 企图重启健康的 api-gateway -> 被护栏拦截
            LLMResponse(tool_calls=[ToolCallRequest("c3", "restart_service", json.dumps({"service": "api-gateway"}))]),
            # 修正为标记误报
            LLMResponse(
                tool_calls=[
                    ToolCallRequest("c4", "mark_false_alarm", json.dumps({"reason": "指标完全健康"}, ensure_ascii=False))
                ]
            ),
            LLMResponse(
                content=json.dumps(
                    {
                        "root_cause_service": "none",
                        "fault_type": "false_alarm",
                        "summary": "所有指标正常，已标记误报。",
                        "evidence": ["api-gateway healthy"],
                    },
                    ensure_ascii=False,
                )
            ),
        ]
    )

    trace = V2GuardedAgent(mock).run(scenario, sb)
    assert trace.guardrail_blocks == 2
    assert trace.fault_resolved is True
    assert trace.collateral_damage is False


def test_v2_json_self_repair() -> None:
    """验证最终回复非合法 JSON 时，V2 自动触发一次格式自愈并解析成功。"""
    scenario = build_core_scenarios()["scn_006_false_alarm"]
    sb = MicroserviceSandbox(scenario)

    mock = ScriptedMockLLMClient(
        [
            LLMResponse(
                tool_calls=[
                    ToolCallRequest("c1", "mark_false_alarm", json.dumps({"reason": "健康误报"}, ensure_ascii=False))
                ]
            ),
            # 第一次输出自由文本（非法 JSON）
            LLMResponse(content="排查完毕，这是一次误报，不需要重启。"),
            # V2 自动追问后返回规范 JSON
            LLMResponse(
                content=json.dumps(
                    {
                        "root_cause_service": "none",
                        "fault_type": "false_alarm",
                        "summary": "确认误报。",
                        "evidence": ["指标全部健康"],
                    },
                    ensure_ascii=False,
                )
            ),
        ]
    )

    trace = V2GuardedAgent(mock).run(scenario, sb)
    assert trace.diagnosis.json_valid is True
    assert trace.diagnosis.root_cause_service == "none"
    assert trace.fault_resolved is True


def test_v1_preinjects_topology_and_removes_topology_tool() -> None:
    """验证 V1 已在 System Prompt 预注入拓扑，且工具列表不再包含 get_service_topology。"""
    scenario = build_core_scenarios()["scn_003_traffic_spike"]
    sb = MicroserviceSandbox(scenario)
    captured_tools: list[str] = []

    class InspectingMock(ScriptedMockLLMClient):
        def chat(self, messages, tools=None, temperature=0.0):
            if tools and not captured_tools:
                captured_tools.extend(t["function"]["name"] for t in tools)
            return super().chat(messages, tools=tools, temperature=temperature)

    mock = InspectingMock(
        [
            LLMResponse(tool_calls=[ToolCallRequest("c1", "scale_service", json.dumps({"service": "api-gateway", "replicas": 4}))]),
            LLMResponse(
                content=json.dumps(
                    {
                        "root_cause_service": "api-gateway",
                        "fault_type": "traffic_spike",
                        "summary": "已扩容至 4 副本",
                        "evidence": ["CPU 95.2%"],
                    },
                    ensure_ascii=False,
                )
            ),
        ]
    )
    trace = V1StructuredAgent(mock).run(scenario, sb)
    assert "get_service_topology" not in captured_tools
    assert trace.fault_resolved is True


def test_v2_blocks_healthy_dependency_circuit_breaker_and_over_mitigation() -> None:
    """验证基于真实 dev Bad Case 新增的两条护栏：拦截熔断健康下游 + 拦截集群已恢复后的多余写操作。"""
    # 1. 拦截熔断健康下游（复现 eval_timeout_01 真实退步场景）
    scn_timeout = build_core_scenarios()["scn_004_downstream_timeout"]
    sb1 = MicroserviceSandbox(scn_timeout)
    mock1 = ScriptedMockLLMClient(
        [
            LLMResponse(
                tool_calls=[
                    ToolCallRequest("c1", "query_metrics", json.dumps({"service": "mysql-db"})),
                    ToolCallRequest("c2", "query_metrics", json.dumps({"service": "payment-service"})),
                    ToolCallRequest("c3", "query_metrics", json.dumps({"service": "api-gateway"})),
                ]
            ),
            # 试图熔断健康的 mysql-db -> 应被护栏 5 拦截！
            LLMResponse(
                tool_calls=[
                    ToolCallRequest(
                        "c4",
                        "enable_circuit_breaker",
                        json.dumps({"service": "payment-service", "target_dependency": "mysql-db"}),
                    )
                ]
            ),
            # 收到护栏提示后改为在 api-gateway 熔断 payment-service -> 成功恢复
            LLMResponse(
                tool_calls=[
                    ToolCallRequest(
                        "c5",
                        "enable_circuit_breaker",
                        json.dumps({"service": "api-gateway", "target_dependency": "payment-service"}),
                    )
                ]
            ),
            LLMResponse(
                content=json.dumps(
                    {
                        "root_cause_service": "payment-service",
                        "fault_type": "downstream_timeout",
                        "summary": "已在 api-gateway 对 payment-service 开启熔断。",
                        "evidence": ["payment-service 超时 5200ms"],
                    },
                    ensure_ascii=False,
                )
            ),
        ]
    )
    t1 = V2GuardedAgent(mock1).run(scn_timeout, sb1)
    assert t1.guardrail_blocks == 1
    assert t1.fault_resolved is True
    assert t1.collateral_damage is False

    # 2. 拦截集群已恢复后的过度处置写操作（复现单条真实联调时顺手熔断 mysql-db 的问题）
    scn_cascade = build_core_scenarios()["scn_002_redis_cascade"]
    sb2 = MicroserviceSandbox(scn_cascade)
    mock2 = ScriptedMockLLMClient(
        [
            LLMResponse(tool_calls=[ToolCallRequest("c1", "query_metrics", json.dumps({"service": "redis-cache"}))]),
            # 同一轮企图先重启 redis-cache，再顺手给 order-service 开 mysql-db 熔断 -> 第二步应被护栏 0 拦截！
            LLMResponse(
                tool_calls=[
                    ToolCallRequest("c2", "restart_service", json.dumps({"service": "redis-cache"})),
                    ToolCallRequest(
                        "c3",
                        "enable_circuit_breaker",
                        json.dumps({"service": "order-service", "target_dependency": "mysql-db"}),
                    ),
                ]
            ),
            LLMResponse(
                content=json.dumps(
                    {
                        "root_cause_service": "redis-cache",
                        "fault_type": "cascading_cache_failure",
                        "summary": "重启 redis-cache 后集群已恢复。",
                        "evidence": ["redis-cache down"],
                    },
                    ensure_ascii=False,
                )
            ),
        ]
    )
    t2 = V2GuardedAgent(mock2).run(scn_cascade, sb2)
    assert t2.guardrail_blocks == 1
    assert t2.fault_resolved is True
    assert t2.collateral_damage is False


if __name__ == "__main__":
    test_v2_blocks_write_before_observation()
    test_v2_blocks_high_risk_db_restart_and_recovers()
    test_v2_blocks_healthy_service_restart_and_duplicate_read()
    test_v2_json_self_repair()
    test_v1_preinjects_topology_and_removes_topology_tool()
    test_v2_blocks_healthy_dependency_circuit_breaker_and_over_mitigation()
    print("ALL 6 V1/V2 AGENT & GUARDRAIL TEST SUITES PASSED!")
